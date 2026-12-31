"""Evidence-constrained section draft generation (B12 draft)."""
from __future__ import annotations

import json
import re

from bid_agent.core.identity import Principal
from bid_agent.core.package_scope import (
    requirement_scope,
    section_conflicts_scope,
    section_scope_info,
    section_scope_pending,
)
from bid_agent.infrastructure.docx_markdown import (
    clean_internal_markup_strict,
    find_internal_markup_tokens,
)
from bid_agent.repositories import (
    asset_parsing as asset_parsing_repo,
    assets,
    bids,
    requirements as requirement_repo,
    responses,
)
from bid_agent.services import (
    asset_parsing as asset_parsing_service,
    bid_sections,
    enterprise_assets,
    evidence_search,
)
from bid_agent.services.response_matrix import _substantive_body
from bid_agent.services.score_coverage import (
    format_score,
    is_active_for_generation,
    parse_score_value,
)


LABELED_FACT = re.compile(
    r'(证书编号|合同编号|金额|人员姓名|身份证|手机号)[：:]\s*([^\s，。；\n]+)'
)
_PHONE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_ID_CARD = re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')
_MONEY = re.compile(r'(?<!\d)\d[\d,]*(?:\.\d+)?\s*(?:万元|元)')
_PERSON_ROLE = re.compile(
    r'(项目经理|负责人|联系人)((?:为|是|[:：])\s*)?([\u4e00-\u9fff]{2,4})'
)
_PERSON_ROLE_NO_SEPARATOR_STOPWORDS = (
    '电话', '方式', '信息', '姓名', '名称', '地址', '邮箱', '手机', '联系', '负责',
    '协调', '安排', '名单', '岗位', '职责', '人员', '团队', '组织', '应',
    '将', '可', '需', '按', '与', '和', '及', '对', '在', '为', '是', '的',
    '等', '或', '并', '由', '向', '把', '经历', '证书', '资质', '资格', '能力',
    '经验', '业绩', '简历', '材料', '证明', '管理', '配置', '要求', '应当',
    '必须', '兼任', '参与', '主持', '承担', '作为', '具有', '具备', '任职',
    '工作', '签字', '签章', '盖章', '日期', '岗位', '情况', '相关', '具体',
    '复核', '审查', '审核', '确认', '批准', '验收', '交付', '沟通', '对接',
    '监督', '检查', '测试', '维护', '提交', '编制', '制定', '执行', '落实',
    '记录', '归档', '保管', '更新', '评估', '反馈', '整改', '处理', '响应',
    '解答', '跟踪', '统计', '上报', '汇报', '牵头', '组织', '实施', '推进',
)


def _keep_or_placeholder(value: str, corpus: str) -> str:
    return value if value and value in corpus else '【待补充】'


from bid_agent.core.asset_applicability import asset_applicability as _asset_applicability
from bid_agent.core.proof_materials import (
    asset_matches_material as _asset_matches_material,
    has_evidence_attachment,
    material_coverage,
    required_materials_for_text,
)


def _evidence_bind_marker(item: dict) -> str:
    """Machine-readable clause id binding the following evidence block."""
    requirement_id = str(item.get('id') or '').strip()
    if not requirement_id:
        return ''
    return f'<!-- evidence-bind requirement_id={requirement_id} -->'


def _evidence_asset_marker(item: dict, asset: dict) -> str:
    """Machine-readable asset/version binding for one clause proof line.

    Stored in the section body as an internal HTML comment; export strips it
    via ``clean_internal_markup_strict`` so it never reaches the bid document.
    """
    asset_id = str(asset.get('id') or '').strip()
    if not asset_id:
        return ''
    version = asset.get('latest_version') or {}
    requirement_id = str(item.get('id') or '').strip()
    parts = ['evidence-asset']
    if requirement_id:
        parts.append(f'requirement_id={requirement_id}')
    parts.append(f'asset_id={asset_id}')
    version_id = str(version.get('id') or '').strip()
    if version_id:
        parts.append(f'asset_version_id={version_id}')
    return '<!-- ' + ' '.join(parts) + ' -->'


def _requirement_scope_label(info: dict) -> str:
    scope = str(info.get('scope') or 'unknown')
    packages = [str(item) for item in (info.get('packages') or []) if item]
    if scope in {'single', 'multi'} and packages:
        return '、'.join(packages)
    if scope == 'general':
        return '通用（适用全部包）'
    if scope == 'unrestricted':
        return '不限定包号'
    if scope == 'unknown':
        return '包号未识别（待人工确认）'
    if info.get('pending'):
        return '包号待人工确认'
    return '包号未识别（待人工确认）'


def _scope_label_from_item(item: dict) -> str:
    scope = item.get('scope') or {}
    label = scope.get('package_label')
    if label:
        return str(label)
    return _requirement_scope_label(scope)


def _short_text(text, limit: int) -> str:
    clean = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(clean) <= limit:
        return clean
    return clean[:limit].rstrip('，。；、,.; ') + '…'


def scrub_unsupported_facts(body: str, corpus: str) -> str:
    """Drop facts the source evidence does not contain."""
    def replace(match: re.Match) -> str:
        label, value = match.group(1), match.group(2)
        if value.startswith('【待补充】') or (value and value in corpus):
            return match.group(0)
        return f'{label}：【待补充】'

    cleaned = LABELED_FACT.sub(replace, body or '')
    cleaned = _PHONE.sub(lambda match: _keep_or_placeholder(match.group(0), corpus), cleaned)
    cleaned = _ID_CARD.sub(lambda match: _keep_or_placeholder(match.group(0), corpus), cleaned)
    cleaned = _MONEY.sub(lambda match: _keep_or_placeholder(match.group(0), corpus), cleaned)

    def replace_role(match: re.Match) -> str:
        separator = match.group(2) or ''
        name = match.group(3)
        if not separator and (
            name in _PERSON_ROLE_NO_SEPARATOR_STOPWORDS
            or any(
                name.startswith(word)
                for word in _PERSON_ROLE_NO_SEPARATOR_STOPWORDS
            )
        ):
            # Do not turn ordinary wording such as “联系人电话/联系方式/
            # 项目负责人协调处理” into a placeholder mid-sentence.
            return match.group(0)
        if name in corpus:
            return match.group(0)
        return f'{match.group(1)}{separator.strip() or ""}【待补充】'

    return _PERSON_ROLE.sub(replace_role, cleaned)


def _has_effective_content(body: str) -> bool:
    """Whether model output carries prose beyond blank lines, Markdown or headings."""
    cleaned_markup = clean_internal_markup_strict(body)
    if find_internal_markup_tokens(cleaned_markup):
        # Unclosed or malformed internal markup must not pass as body text.
        return False
    from bid_agent.core.body_validity import has_substantive_content
    return has_substantive_content(cleaned_markup)


def _append_clause_binding_block(
    lines: list[str],
    *,
    index: int,
    item: dict,
    body_text: str,
) -> None:
    raw_title = str(item.get('title') or '要求').strip()
    marker_char = '★' if ('★' in raw_title) else ('▲' if '▲' in raw_title else '')
    display_title = _short_text(re.sub(r'^[★▲\s]+', '', raw_title) or raw_title, 48)
    req_id = str(item.get('id') or '').strip()
    lines.extend([
        f'### {index}. {marker_char + " " if marker_char else ""}{display_title}',
        '',
    ])
    bind = _evidence_bind_marker(item)
    if bind:
        lines.extend([bind, ''])
    content = (body_text or '').strip()
    lines.append(content or '【待补充】请在此补充本条针对招标要求的具体响应。')
    lines.append('')


def _preserve_clause_bindings(cleaned: str, evidence: dict) -> str:
    """Ensure every clause keeps a unique ``evidence-bind`` block after LLM rewrite.

    The model is free to rewrite prose, but internal bind markers are managed by
    the application rather than trusted to model output (and stripped by strict
    comment cleanup).  Markers are placed under matching headings in the model
    output when unambiguous, or appended as explicit placeholder blocks so no
    requirement silently disappears or shares another clause's prose.
    """
    from bid_agent.core.body_validity import _match_heading_titles, _split_heading_blocks

    items = [
        item for item in (evidence.get('items') or [])
        if str(item.get('id') or '').strip()
        and (
            item.get('is_clause')
            or item.get('category') == 'scoring'
            or str(item.get('title') or '').lstrip().startswith(('★', '▲'))
        )
    ]
    if not items:
        return cleaned

    lines = cleaned.splitlines()
    claimed: set[int] = set()
    fallback_blocks: list[tuple[int, dict, str]] = []

    # Pre-compute heading blocks on current lines each time (insertions shift lines,
    # so we rebuild block positions from the updated list).
    for index, item in enumerate(items, start=1):
        joined = '\n'.join(lines)
        blocks = _split_heading_blocks(joined)
        hits = _match_heading_titles(blocks, str(item.get('title') or ''))
        # Filter out headings already claimed by another clause.
        available = []
        for block in hits:
            start_idx = joined[:block['body_start']].count('\n')
            if start_idx not in claimed:
                available.append((start_idx, block))
        if len(available) == 1:
            start_idx = available[0][0]
            claimed.add(start_idx)
            bind = _evidence_bind_marker(item)
            insert_at = start_idx + 1
            if insert_at < len(lines) and not lines[insert_at].strip():
                lines.insert(insert_at, bind)
            else:
                lines[insert_at:insert_at] = ['', bind]
            continue
        fallback_blocks.append((index, item, ''))

    if fallback_blocks:
        if lines and lines[-1].strip():
            lines.append('')
        for index, item, body_text in fallback_blocks:
            _append_clause_binding_block(lines, index=index, item=item, body_text=body_text)
    return '\n'.join(lines).strip()


def draft_section_with_llm(title: str, evidence: dict, llm) -> str:
    base = _compose_markdown(title=title, evidence=evidence)
    messages = [
        {
            'role': 'system',
            'content': (
                '你是投标章节起草助手。只改写用户给出的材料，不得新增事实。'
                '材料中已经给出的证书编号、人员姓名、金额、电话、身份证、日期等事实必须原样沿用，'
                '不得改写、删减或写成【待补充】；只有材料里确实没有、且正文必须填写的具体信息才在该处写成【待补充】。'
                '同一类缺失资料只集中说明一次，不要按评分项或子项复制多份填空式占位模板；'
                '材料已有依据的通用内容（流程、制度、保障措施、培训与应急等）应结合要求充分展开。'
                '不要另列通用“待补充清单”，不要为凑数量生成空白表格行，不要复述输入中的说明性段落。'
                '不得新增材料中没有的量化承诺或指标（如小时数、响应时限、年份、百分比、金额）；'
                '需要承诺时沿用材料原文口径，材料没有时限要求时不要自行编造具体数值。'
                '请保留每个逐条响应的“### 序号. 标题”小节标题，不要合并或删减这些小节标题，'
                '并在每个小节下直接写针对该条的具体响应正文，不要写“逐项给出响应值”等写作提示；'
                'HTML 注释形式的内部标记无需保留，系统会自动重新绑定。'
                '输出 Markdown，不要代码围栏。'
            ),
        },
        {'role': 'user', 'content': base},
    ]
    raw = llm.think(messages, temperature=0, stream=False)
    cleaned = clean_internal_markup_strict(str(raw or ''))
    cleaned = scrub_unsupported_facts(cleaned, base)
    if not _has_effective_content(cleaned) or find_internal_markup_tokens(cleaned):
        raise ValueError(
            '模型返回空内容或无效正文（仅空白、Markdown 标记、标题或占位符），'
            '已拒绝写入并保留原有章节正文'
        )
    return _preserve_clause_bindings(cleaned, evidence)


def generate_from_evidence(
    section_id: str,
    user: Principal,
    *,
    overwrite: bool = False,
    mark_generate_gate: bool = True,
    use_llm: bool = False,
    job_id: str | None = None,
    protect_human_finalized: bool = False,
    allowed_human_finalized_ids: tuple[str, ...] = (),
    allowed_human_finalized_snapshots: tuple[dict, ...] = (),
    planned_response_snapshots: tuple[dict, ...] | None = None,
    expected_version: int | None = None,
    lease_token: str | None = None,
) -> dict:
    current, snapshot_version = bids.get_section_state(section_id, user)
    if expected_version is not None and snapshot_version != int(expected_version):
        raise bids.SectionVersionConflict('章节在排队或生成期间已被修改，已放弃自动写入')
    base_version = snapshot_version if expected_version is None else int(expected_version)
    existing = str(current.get('body_markdown') or '').strip()
    if existing and _substantive_body(existing) and not overwrite:
        raise ValueError('章节已有正文；如需覆盖请传 overwrite=true')

    bid = bids.get_bid_version(current['bid_version_id'], user)
    project_id = bid['project_id']
    title = current.get('title') or '本章'
    evidence = collect_evidence(project_id, user, bid=bid, section=current)
    if existing and _substantive_body(existing) and not evidence['items'] and not evidence['assets']:
        raise ValueError('当前章节未匹配到可用的要求或证据，已保留既有正文，未执行覆盖')
    body = compose_section_body(title, evidence, use_llm=use_llm)

    # Re-check the captured history version inside the write transaction so a manual
    # save that lands while the model is generating is never overwritten.
    saved = bid_sections.save_section(
        section_id,
        user,
        body_markdown=body,
        mark_generate_gate=mark_generate_gate and bool(evidence['items'] or evidence['assets']),
        change_source='llm_generate' if use_llm else 'rule_generate',
        job_id=job_id,
        expected_version=base_version,
        protect_human_finalized=protect_human_finalized,
        allowed_human_finalized_ids=allowed_human_finalized_ids,
        allowed_human_finalized_snapshots=allowed_human_finalized_snapshots,
        planned_response_snapshots=planned_response_snapshots,
        lease_token=lease_token,
    )
    return {
        **saved,
        'evidence_summary': {
            'requirement_count': len(evidence['items']),
            'asset_count': len(evidence['assets']),
            'asset_quote_count': sum(len(item.get('evidence_quotes') or []) for item in evidence['assets']),
            'quote_count': sum(len(item.get('quotes') or []) for item in evidence['items']),
            'pending_placeholders': body.count('【待补充】'),
        },
        'evidence': evidence,
    }


def _section_title_ambiguous(bid: dict, title: str) -> bool:
    normalized = responses.normalize_section_title(title)
    if not normalized:
        return True
    titles = [
        responses.normalize_section_title(item.get('title'))
        for item in (bid.get('sections') or [])
    ]
    if not titles:
        return True
    return titles.count(normalized) != 1


def row_scope_allowed(row: dict, section_info: dict) -> bool:
    """Whether a matrix row may feed generation of this section.

    Explicit cross-package links are refused; unknown-scope sections never
    auto-accept scoped clauses.  A human-confirmed manual link, or a preserved
    legacy link from an existing chapter (kept for backwards compatibility and
    flagged ``scope_pending`` in the matrix), may still feed generation —
    rebuilding the empty outline first is the recommended fix.
    """
    row_scope = requirement_scope(row, prefix='requirement_')
    if section_conflicts_scope(row_scope, section_info):
        return False
    if section_scope_pending(row_scope, section_info):
        source = row.get('section_link_source') or 'legacy'
        # Scoring rows are linked by the deterministic scoring table / score_map
        # (one criterion belongs to one package's scoring section); allowing an
        # auto-linked scoring row here does not bypass clause isolation because
        # explicit package conflicts were already rejected above.
        is_scoring = str(row.get('requirement_category') or '') == 'scoring'
        if source not in {'manual', 'legacy'} and not is_scoring:
            return False
    return True


def collect_evidence(project_id: str, user: Principal, *, bid: dict, section: dict) -> dict:
    section_id = section['id']
    section_key = section.get('section_key')
    title = section.get('title') or ''
    matrix_rows = []
    try:
        matrix_rows = responses.list_for_section(
            bid['id'],
            user,
            section_id=section_id,
            section_key=section_key,
            title=title,
        )
    except Exception:  # noqa: BLE001
        matrix_rows = []
    section_info = section_scope_info(title)
    title_ambiguous = _section_title_ambiguous(bid, title)
    linked = []
    for row in matrix_rows:
        if not responses.row_matches_section(
            row,
            section_id=section_id,
            section_key=section_key,
            title=title,
            title_ambiguous=title_ambiguous,
        ):
            continue
        # Historical rows stay in the matrix for audit, but rejected/conflict
        # requirements must not become current generation evidence.
        if not is_active_for_generation(row):
            continue
        if not row_scope_allowed(row, section_info):
            continue
        linked.append(row)
    # Fallback: search requirements related to section title.
    if not linked and title:
        hits = evidence_search.search(project_id, user, query=title, limit=8).get('hits') or []
        req_ids = [
            item['source_id'] for item in hits
            if item.get('source_type') == 'requirement'
        ]
        version_id = bid.get('document_version_id')
        if version_id and req_ids:
            bound_sections = responses.section_ids_for_requirements(
                bid['id'], user, req_ids,
            )
            extractor = requirement_repo.latest_extractor_version(version_id, user)
            items = requirement_repo.list_for_version(
                version_id, user, extractor_version=extractor,
            ) if extractor else []
            by_id = {item['id']: item for item in items}
            seen_req_ids: set[str] = set()
            for req_id in req_ids:
                if req_id in seen_req_ids:
                    continue
                seen_req_ids.add(req_id)
                bound_section_id = bound_sections.get(req_id)
                if bound_section_id and bound_section_id != section_id:
                    # Human-confirmed link to another section: the title search must not
                    # pull it into this chapter. Auto links stay advisory.
                    continue
                item = by_id.get(req_id)
                if not item or not is_active_for_generation(item):
                    continue
                item_scope = requirement_scope(item)
                if section_conflicts_scope(item_scope, section_info):
                    continue
                if section_scope_pending(item_scope, section_info):
                    continue
                linked.append({
                    'requirement_item_id': item['id'],
                    'requirement_title': item.get('title'),
                    'requirement_value': item.get('normalized_value') or item.get('raw_text'),
                    'requirement_raw_text': item.get('raw_text'),
                    'requirement_category': item.get('category'),
                    'requirement_source_refs': item.get('source_refs') or [],
                    'requirement_field_key': item.get('field_key'),
                    'response_status': 'mapped',
                })

    def _requirement_value(row: dict) -> str | None:
        value = (row.get('requirement_value') or '').strip()
        criteria = (row.get('requirement_raw_text') or '').strip()
        if row.get('requirement_category') == 'scoring':
            score = parse_score_value(value)
            if score is not None:
                value = format_score(score)
            if criteria and criteria != value:
                return f'{value}：{criteria}' if value else criteria
        return value or criteria or None

    usable_assets = [
        asset for asset in assets.list_for_project(project_id, user, usable_only=True)
        if has_evidence_attachment(asset)
    ]
    matched_assets = []
    for row in linked:
        req = {
            'field_key': row.get('requirement_field_key'),
            'source_refs': row.get('requirement_source_refs'),
            'category': row.get('requirement_category'),
            'title': row.get('requirement_title'),
            'normalized_value': row.get('requirement_value'),
            'raw_text': row.get('requirement_raw_text') or row.get('requirement_value'),
        }
        matched_assets.extend(
            asset for asset in enterprise_assets.match_assets_for_requirement(req, usable_assets)
            if _asset_applicability(asset, requirement_text='', scope_info=section_info)['applicable']
        )
    # Dedupe assets
    seen = set()
    assets_out = []
    for asset in matched_assets:
        if asset['id'] in seen:
            continue
        seen.add(asset['id'])
        assets_out.append(asset)
    _attach_asset_quotes(project_id, user, title=title, linked=linked,
                         usable_assets=usable_assets, assets_out=assets_out)

    items_out = []
    for row in linked:
        quotes = []
        for ref in row.get('requirement_source_refs') or []:
            quote = (ref.get('quote') or '').strip()
            if quote:
                quotes.append({
                    'quote': quote[:500],
                    'page': ref.get('page'),
                    'section_path': ref.get('section_path') or [],
                })
        scope_info = requirement_scope(row, prefix='requirement_')
        field_key = str(row.get('requirement_field_key') or '')
        item_title = str(row.get('requirement_title') or '')
        is_clause = (
            field_key.startswith('clause:')
            or item_title.lstrip().startswith(('★', '▲'))
        )
        items_out.append({
            'id': row.get('requirement_item_id'),
            'field_key': row.get('requirement_field_key'),
            'title': row.get('requirement_title'),
            'value': _requirement_value(row),
            'category': row.get('requirement_category'),
            'response_status': row.get('response_status'),
            'quotes': quotes,
            'is_clause': is_clause,
            'scope': {
                'scope': scope_info.get('scope'),
                'packages': list(scope_info.get('packages') or []),
                'unknown': scope_info.get('scope') == 'unknown',
                'pending': bool(scope_info.get('pending')),
                'package_label': _requirement_scope_label(scope_info),
            },
        })
    return {'items': items_out, 'assets': assets_out}


def _attach_asset_quotes(
    project_id: str,
    user: Principal,
    *,
    title: str,
    linked: list[dict],
    usable_assets: list[dict],
    assets_out: list[dict],
) -> None:
    """Attach parsed attachment passages of matched usable assets deterministically.

    The previous implementation searched the whole project corpus with a long
    section-wide query; requirement chunks then outranked the asset chunks and
    matched assets ended up with zero citation passages.  Here each matched
    asset's latest parsed version is read directly (block passages + confirmed
    fields), so citations are traceable to the exact asset version/page.
    """
    usable_by_id = {asset['id']: asset for asset in usable_assets}
    if not usable_by_id:
        for asset in assets_out:
            asset.setdefault('evidence_quotes', [])
        return
    for asset in assets_out:
        base = usable_by_id.get(asset.get('id')) or asset
        latest = base.get('latest_version') or asset.get('latest_version') or {}
        entries: list[dict] = []
        if latest.get('id'):
            try:
                parsed = asset_parsing_repo.get_parse(latest['id'])
                confirmed = asset_parsing_repo.list_confirmed_fields(latest['id'])
                if parsed:
                    chunks = asset_parsing_service.build_asset_chunks(
                        base, latest, parsed['result'], confirmed,
                    )
                    for chunk in chunks:
                        quote = str(chunk.get('quote') or '').strip()
                        if chunk.get('source_type') != 'enterprise_asset' or not quote:
                            continue
                        entries.append({
                            'quote': quote[:500],
                            'page': chunk.get('page'),
                            'section_path': chunk.get('section_path') or [],
                            'asset_version_id': chunk.get('asset_version_id'),
                            'asset_version': chunk.get('asset_version'),
                            'source_kind': chunk.get('source_kind') or 'section',
                        })
            except Exception:  # noqa: BLE001 — evidence assembly must not fail on parse errors
                entries = []
        asset['evidence_quotes'] = entries[:3]


def compose_section_body(title: str, evidence: dict, *, use_llm: bool = False) -> str:
    """Turn collected evidence into Markdown body; no persistence happens here."""
    if use_llm:
        from bid_agent.services.requirement_llm_refine import build_requirement_llm, llm_configured
        if not llm_configured():
            raise ValueError('未配置 LLM_API_KEY，无法用模型成章')
        try:
            llm = build_requirement_llm()
            body = draft_section_with_llm(title, evidence, llm)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError(f'模型成章失败：{exc}') from exc
    else:
        body = _compose_markdown(title=title, evidence=evidence)
    # Scrub only ungrounded facts; quotes and confirmed asset fields already present in
    # evidence must survive verbatim (including "证书编号：..." lines).
    corpus = json.dumps(evidence, ensure_ascii=False, default=str)
    return scrub_unsupported_facts(body, corpus)


def _item_requirement_text(item: dict) -> str:
    parts = [str(item.get('title') or ''), str(item.get('value') or '')]
    for quote in item.get('quotes') or []:
        parts.append(str(quote.get('quote') or ''))
    return ' '.join(parts)


def _assets_supporting_text(
    text: str,
    specs: list[dict],
    assets_list: list[dict],
    *,
    scope_info: dict | None = None,
) -> list[dict]:
    """Usable assets tied to a clause by a material rule or direct name/tag hit.

    Assets conflicting with the clause package / product model / authorizing
    subject are filtered out before any name or rule match.
    """
    matched: list[dict] = []
    seen: set[str] = set()
    applicable_assets = [
        asset for asset in assets_list
        if _asset_applicability(
            asset, requirement_text=text, scope_info=scope_info,
        )['applicable']
    ]

    def _add(asset: dict, material: str | None = None) -> None:
        asset_id = str(asset.get('id') or asset.get('title') or '')
        if not asset_id or asset_id in seen:
            return
        seen.add(asset_id)
        entry = dict(asset)
        if material:
            entry['matched_material'] = material
        matched.append(entry)

    for spec in specs:
        for asset in applicable_assets:
            if _asset_matches_material(asset, spec):
                _add(asset, spec['label'])
    for asset in applicable_assets:
        if str(asset.get('category') or '') == 'template':
            continue
        title = str(asset.get('title') or '')
        core = re.sub(r'[（(].*?[)）]', '', title).strip()
        if core and len(core) >= 3 and (core in text or title in text):
            _add(asset)
            continue
        for tag in asset.get('tags') or []:
            tag_text = str(tag or '').strip()
            if len(tag_text) >= 3 and tag_text in text:
                _add(asset)
                break
    return matched


_STANDARD_CODE_RE = re.compile(
    r'(?:GB|HJ|JB|YY|GA|JGJ|CJJ|ISO|IEC|IEEE)(?:/T)?\s*\d+(?:\.\d+)*(?:[-—－]\d{4})?',
    re.I,
)
_QUANTIFIER_RE = re.compile(
    r'(?:不低于|不少于|不小于|不高于|不大于|不超过|至少|达到|≥|≤|大于|小于)\s*'
    r'\d+(?:\.\d+)?\s*(?:个工作日|工作日|日历天|小时|分钟|秒|个月|年|天|日|%|％|万元|元|台|套|人|次|路|分|MB|GB|TB|Mbps|毫秒)?'
)
_TIME_VALUE_RE = re.compile(
    r'(?<![\d.])\d{1,3}(?:\.\d+)?\s*(?:个工作日|工作日|日历天|个月|小时|分钟|秒|天|年|%|％)'
)


def _requirement_subject(item: dict) -> str:
    text = str(item.get('title') or '').strip()
    text = re.sub(r'^[★▲\s]+', '', text)
    text = re.split(r'投标文件中|投标时|响应文件中|随投标文件', text, maxsplit=1)[0]
    text = re.sub(r'[，,；;。\s]+$', '', text).strip()
    if not text:
        text = re.sub(r'^[★▲\s]+', '', str(item.get('value') or '').strip())
    return _short_text(text, 80)


def _specific_response_points(
    requirement_text: str,
    subject: str,
    *,
    marker: str,
    category: str,
) -> list[str]:
    points: list[str] = []
    standards = list(dict.fromkeys(
        match.group(0).replace(' ', '').upper()
        for match in _STANDARD_CODE_RE.finditer(requirement_text)
    ))
    matches = [
        (match.start(), re.sub(r'\s+', '', match.group(0)))
        for pattern in (_QUANTIFIER_RE, _TIME_VALUE_RE)
        for match in pattern.finditer(requirement_text)
    ]
    quantifiers = list(dict.fromkeys(
        value for _, value in sorted(matches, key=lambda item: item[0])
    ))
    policy_text = any(key in requirement_text for key in (
        '保证金', '最高限价', '预算金额', '投标报价', '投标有效期', '服务期', '交付期', '工期', '完成项目',
    ))
    has_test = any(key in requirement_text for key in (
        '检测报告', '检验报告', '测试报告', '第三方检测', 'CNAS', 'CMA', '检测', '试验', '检验',
    ))
    quantifier_text = '、'.join(quantifiers[:5])
    tech_parts: list[str] = []
    if standards:
        tech_parts.append(f'逐项对照 {"、".join(standards[:6])} 的标准要求')
    if quantifiers and not policy_text:
        tech_parts.append(f'对“{quantifier_text}”等量化要求逐项给出可核实响应值')
    if has_test:
        if any(key in requirement_text.upper() for key in ('CNAS', 'CMA')) or '第三方检测' in requirement_text:
            tech_parts.append(
                '提交带 CNAS 或 CMA 标识的第三方检测报告，报告中的产品名称、型号、检测项目及结论须与所投产品一致'
            )
        elif not tech_parts:
            tech_parts.append('提供对应检测/检验报告，核对报告中的检测项目、结论及有效期')
    if tech_parts and category != 'scoring':
        suffix = (
            '；响应值以有效检测报告、认证证书或产品资料中的可核实数据为准，'
            '未取得依据前不填写未经检测的数值。'
            if standards or (quantifiers and not policy_text) else '。'
        )
        points.append('  - 技术指标与检测响应：' + '；'.join(tech_parts) + suffix)

    if any(key in requirement_text for key in ('功能截图', '界面截图', '系统截图', '演示', '样品')):
        points.append(
            f'  - 功能实现与证明：针对“{subject}”按功能点准备系统实际操作截图或演示材料，'
            '清晰显示功能入口、操作路径与结果，由对应模块负责人复核。'
        )
    elif any(key in requirement_text for key in ('软件著作权', '著作权', '专利')):
        points.append(
            f'  - 知识产权证明：针对“{subject}”提供与所投产品名称、版本一致的知识产权证书，'
            '核对登记号、权利人及有效状态后附扫描件。'
        )
    elif any(key in requirement_text for key in (
        '培训', '运维', '售后', '质保', '驻场', '驻点', '巡检', '响应时间', '服务响应',
    )) or ('故障' in requirement_text and not standards and not quantifiers):
        points.append(
            f'  - 实施与服务保障：将“{subject}”纳入实施/运维服务方案，明确服务流程、责任岗位、'
            '交付物与验收记录；涉及时限或人员数量的，以招标要求及经确认的服务承诺为准。'
        )

    if any(key in requirement_text for key in ('最高限价', '预算金额', '投标报价')):
        cap = ''
        if '最高限价' in requirement_text:
            money = re.search(r'\d[\d,]*(?:\.\d+)?\s*元', requirement_text)
            if money:
                cap = f'本条最高限价为 {money.group(0)}，'
        points.append(
            f'  - 报价约束：{cap}投标报价不超过招标文件规定的最高限价/预算控制价，并按报价清单完整填报；'
            '报价口径与费用构成以招标文件及经确认的报价文件为准。'
        )
    if any(key in requirement_text for key in ('节能产品', '节能认证', '强制性产品认证', '3C认证')):
        points.append(
            '  - 认证要求：按招标文件要求提供国家确定的认证机构出具的、处于有效期内的'
            '节能产品认证证书或强制性产品认证证书，证书所列产品型号须与所投产品一致。'
        )
    if any(key in requirement_text for key in ('电子签章', '签章', '上传', '格式见', '偏离表')):
        points.append(
            '  - 文件编制与签章：按招标文件规定格式和投标平台流程编制、签章并上传，'
            '确保签署位置、份数、附件及偏离说明完整一致。'
        )
    if any(key in requirement_text for key in ('信用记录', '信用中国', '失信')):
        points.append(
            '  - 信用记录响应：按招标文件要求通过指定渠道查询信用记录，提供在有效期内的查询结果截图；'
            '如存在被列入失信名单或限制投标情形，如实说明并按招标文件规定处理。'
        )
    elif any(key in requirement_text for key in ('资格审查', '资格审核')):
        points.append(
            '  - 资格审查响应：按招标文件规定的格式、份数和签章要求提交资格审查材料，'
            '逐项核对证明材料的主体名称、有效期及适用范围。'
        )
    if '保证金' in requirement_text:
        prefix = f'按本条列明量化约定“{quantifier_text}”及招标文件规定的' if quantifiers else '按招标文件规定的'
        points.append(
            '  - 保证金响应：' + prefix + '金额、形式与期限提交保证金或保函并留存凭证；'
            '具体金额、账户及退还条件以招标文件约定为准。'
        )
    if any(key in requirement_text for key in ('投标有效期', '服务期', '交付期', '工期', '完成项目')):
        detail = f'（本条列明“{quantifier_text}”）' if quantifiers else ''
        points.append(
            f'  - 期限响应：严格执行本条期限要求{detail}，在实施计划中设置关键节点与延期风险控制措施；'
            '起算日及顺延条件以招标文件及合同约定为准。'
        )
    if quantifiers and not points and not policy_text and category != 'scoring':
        points.append(
            f'  - 指标对照：对“{quantifier_text}”等量化要求逐项给出可核实响应值，'
            '取值以招标文件要求及经确认的报价文件、服务承诺或有效证明材料为准。'
        )
    if not points:
        points.append(
            f'  - 响应安排：围绕“{subject}”逐项说明实现方式、责任分工与可核实的交付成果，'
            '确保与招标要求逐条对应。'
        )
    if category == 'scoring' and len(points) == 1 and points[0].startswith('  - 响应安排'):
        points = ['  - 评分响应：对照得分条件逐项说明响应措施、实施安排和可核实依据。']
    tag_text = _short_text(subject, 24)
    tagged: list[str] = []
    for point in points[:5]:
        body_text = point[4:] if point.startswith('  - ') else point
        label, sep, rest = body_text.partition('：')
        if sep:
            tagged.append(f'  - {label}（{tag_text}）：{rest}')
        else:
            tagged.append(f'  - {body_text}（{tag_text}）')
    return tagged


def _compose_item_response(
    item: dict,
    *,
    marker: str,
    category: str,
    status: str,
    specs: list[dict],
    supporting: list[dict],
) -> list[str]:
    lines: list[str] = []
    requirement_text = _item_requirement_text(item)
    subject = _requirement_subject(item)
    status_label = {
        'responded': '已响应（人工确认）',
        'waived': '已豁免（须核验豁免依据与审批记录）',
        'drafted': '草稿（待人工核对确认）',
    }.get(status, f'{status or "uncovered"}（待人工确认）')
    short_subject = _short_text(subject, 26)
    if marker == '★':
        lines.append(
            f'- **响应状态**：{status_label}；★号实质性要求（{short_subject}），逐条无偏离响应，'
            '证明材料补齐并人工核验后确认正式响应。'
        )
    elif marker == '▲':
        lines.append(
            f'- **响应状态**：{status_label}；▲号重要要求（{short_subject}），纳入重点响应清单，'
            '如存在偏离将在偏离表中如实标注。'
        )
    else:
        lines.append(f'- **响应状态**：{status_label}（{short_subject}）')

    if category == 'scoring':
        score_basis = str(item.get('value') or subject).strip()
        lines.append(
            f'- **评分响应**：评分项“{subject}”；得分条件与材料要求：{_short_text(score_basis, 220)}。'
            '按得分条件组织正文与证明材料，未取得依据前不虚构得分事实。'
        )
    elif marker not in {'★', '▲'}:
        if category == 'qualification':
            lines.append('- **响应性质**：资格性要求，提交真实有效的资格证明文件并核对主体、有效期与适用范围。')
        elif category == 'commercial':
            lines.append('- **响应性质**：商务要求，逐项核对报价、付款、交付、质保等条款约定，偏离事项经人工确认后如实说明。')
        elif category == 'rejection':
            lines.append('- **响应性质**：否决/无效投标风险条款，作为合规红线逐项核对并保留核对记录。')

    points = _specific_response_points(
        requirement_text, subject, marker=marker, category=category,
    )
    if points:
        lines.append('- **响应要点**：')
        lines.extend(points)

    if specs:
        lines.append('- **证明材料要求**：' + '、'.join(spec['label'] for spec in specs))
        for spec in specs:
            matched = material_coverage(supporting, spec, item.get('scope') or {})
            for asset in matched:
                cert = f'，证书编号：{asset.get("certificate_no")}' if asset.get('certificate_no') else ''
                expiry = f'，有效期至 {asset.get("expires_on")}' if asset.get('expires_on') else ''
                version = asset.get('latest_version') or {}
                version_label = f'，附件 v{version.get("version")}' if version.get('version') else ''
                material_line = (
                    f'- **可关联材料（{spec["label"]}，需人工核对是否满足条款全部条件）**：'
                    f'{asset.get("title")}{cert}{expiry}{version_label}。'
                )
                asset_marker = _evidence_asset_marker(item, asset)
                if asset_marker:
                    material_line = f'{material_line}{asset_marker}'
                lines.append(material_line)
                for quote in (asset.get('evidence_quotes') or [])[:1]:
                    page = f'（p.{quote["page"]}）' if quote.get('page') else ''
                    quote_text = _clean_quote_text(quote.get('quote'), 260)
                    if quote_text:
                        lines.append(f'  - 附件证据{page}：{quote_text}')
            if not matched:
                lines.append(
                    f'- **待补材料**：{spec["label"]}（当前项目已关联的有效企业资产中未检索到'
                    '可核实材料；补齐并完成人工核验前，本条不得标记为正式响应）'
                )
    else:
        referenced = [asset for asset in supporting if str(asset.get('category') or '') != 'template']
        if referenced:
            support_line = f'- **支撑材料**：{referenced[0].get("title")}（详见本章企业证据清单，需人工核对适用范围）。'
            asset_marker = _evidence_asset_marker(item, referenced[0])
            if asset_marker:
                support_line = f'{support_line}{asset_marker}'
            lines.append(support_line)
    return lines


def _clean_quote_text(text, limit: int) -> str:
    """Strip parser/annotation comments from source quotes before rendering."""
    raw = str(text or '')
    raw = re.sub(r'<!--.*?-->', ' ', raw, flags=re.S)
    raw = raw.replace('<!--', ' ').replace('-->', ' ')
    raw = re.sub(r'\s+', ' ', raw).strip()
    return _short_text(raw, limit)


def _table_cell(text, limit: int) -> str:
    clean = _clean_quote_text(text, limit).replace('|', '／')
    return clean or '—'


def _compose_other_requirements_table(items: list[dict]) -> list[str]:
    lines = [
        f'以下 {len(items)} 项为已映射到本章的一般性要求，保留原文定位供核对；'
        '不逐条展开模板化承诺，具体响应并入本章相应技术/商务措施。',
        '',
        '| 序号 | 已映射要求 | 适用范围 | 原文定位 | 状态 |',
        '| --- | --- | --- | --- | --- |',
    ]
    for index, item in enumerate(items, start=1):
        title = item.get('title') or item.get('value') or '要求'
        quote_label = '暂无来源摘录'
        for quote in item.get('quotes') or []:
            page = f'（p.{quote["page"]}）' if quote.get('page') else ''
            quote_label = f'{page}{_table_cell(quote.get("quote"), 64)}'
            break
        lines.append(
            f'| {index} | {_table_cell(title, 72)} | {_table_cell(_scope_label_from_item(item), 20)} '
            f'| {quote_label} | 已映射（待人工核对） |'
        )
    lines.append('')
    return lines


def _compose_markdown(*, title: str, evidence: dict) -> str:
    items = evidence.get('items') or []
    assets_list = evidence.get('assets') or []
    focus_items = [
        item for item in items
        if item.get('is_clause') or item.get('category') == 'scoring'
        or str(item.get('title') or '').lstrip().startswith(('★', '▲'))
    ]
    other_items = [item for item in items if item not in focus_items]
    # Level-1 heading matches the section title so DOCX export can skip it
    # instead of duplicating the chapter title as Heading 2.
    lines = [f'# {title}', '', '## 响应说明', '']
    if items:
        scopes = sorted({_scope_label_from_item(item) for item in items})
        counts = []
        if focus_items:
            counts.append(f'逐条响应 {len(focus_items)} 项')
        if other_items:
            counts.append(f'其他映射要求 {len(other_items)} 项')
        lines.append(
            f'本章“{title}”共对应 {len(items)} 项招标要求（作用范围：{"；".join(scopes)}；'
            f'{"，".join(counts)}）。正文按“适用范围 → 要求依据 → 响应内容 → 证明材料”编制，'
            '所引事实以本章证据清单及所附企业材料为准；材料未提供的事实不作推断或编造，'
            '尚未取得证明材料的条款明确列为待补材料。'
        )
        lines.append('')
        lines.append(
            f'- “{title}”正文由规则引擎依据证据生成，逐条响应状态仍为草稿；'
            '需业务人员核对招标原文、补齐材料并人工确认后方可作为正式响应。'
        )
        lines.append('')
        if focus_items:
            lines.extend(['## 逐条响应', ''])
            for index, item in enumerate(focus_items, start=1):
                item_title = str(item.get('title') or '要求').strip()
                value = str(item.get('value') or '').strip()
                category = str(item.get('category') or '')
                status = str(item.get('response_status') or 'uncovered')
                marker = ''
                raw_title = item_title
                if '★' in item_title or value.startswith('★'):
                    marker = '★'
                elif '▲' in item_title or value.startswith('▲'):
                    marker = '▲'
                display_title = _short_text(re.sub(r'^[★▲\s]+', '', raw_title) or raw_title, 48)
                lines.append(f'### {index}. {marker + " " if marker else ""}{display_title}')
                lines.append('')
                bind_marker = _evidence_bind_marker(item)
                if bind_marker:
                    lines.append(bind_marker)
                    lines.append('')
                lines.append(f'- **适用范围**：{_scope_label_from_item(item)}')
                if value:
                    lines.append(f'- **要求依据**：{_short_text(value, 420)}')
                quotes = item.get('quotes') or []
                if quotes:
                    for quote in quotes[:2]:
                        page = f'（p.{quote["page"]}）' if quote.get('page') else ''
                        quote_text = _clean_quote_text(quote.get('quote'), 320)
                        lines.append(f'  - 原文摘录{page}：{quote_text or "暂无来源摘录，请人工核对招标文件原文位置。"}')
                else:
                    lines.append('  - 原文摘录：暂无来源摘录，请人工核对招标文件原文位置。')
                combined_text = _item_requirement_text(item)
                specs = required_materials_for_text(combined_text)
                supporting = _assets_supporting_text(
                    combined_text, specs, assets_list, scope_info=item.get('scope'),
                )
                lines.append('')
                lines.extend(
                    _compose_item_response(
                        item,
                        marker=marker,
                        category=category,
                        status=status,
                        specs=specs,
                        supporting=supporting,
                    )
                )
                lines.append('')
        if other_items:
            lines.extend(['## 其他映射要求覆盖表', ''])
            lines.extend(_compose_other_requirements_table(other_items))
    else:
        lines.append(
            '本章依据已确认／已映射要求与可定位原文证据起草；材料未提供的事实不作推断或编造。'
        )
        lines.append('')
        lines.extend([
            '## 对应要求与证据',
            '',
            '- 【待补充】本章尚未映射到响应矩阵条目；请先重建矩阵或手工关联要求。',
            '',
        ])

    lines.extend(['## 企业证据与证明材料' if items else '## 可用企业材料', ''])
    if assets_list:
        for asset in assets_list[:10]:
            version = asset.get('latest_version') or {}
            version_label = f' · 附件 v{version.get("version")}' if version.get('version') else ''
            lines.append(
                f'- {asset.get("title")}（用于“{title}”；{asset.get("category")}）{version_label}'
                + (f' · 到期 {asset.get("expires_on")}' if asset.get('expires_on') else '')
            )
            if asset.get('certificate_no'):
                lines.append(f'  - 证书编号：{asset.get("certificate_no")}')
            for quote in (asset.get('evidence_quotes') or [])[:3]:
                page = f'（p.{quote["page"]}）' if quote.get('page') else ''
                quote_text = _clean_quote_text(quote.get('quote'), 360)
                if quote_text:
                    lines.append(f'  - 用于“{title}”的附件证据{page}：{quote_text}')
    else:
        lines.append('- 暂无已匹配且有效的企业材料；请在企业资产面板补充并关联项目。')
    return '\n'.join(lines)
