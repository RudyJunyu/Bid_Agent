"""Evidence-constrained section draft generation (B12 draft)."""
from __future__ import annotations

import json
import re

from bid_agent.core.identity import Principal
from bid_agent.infrastructure.docx_markdown import (
    clean_internal_markup_strict,
    find_internal_markup_tokens,
)
from bid_agent.repositories import assets, bids, requirements as requirement_repo, responses
from bid_agent.services import bid_sections, enterprise_assets, evidence_search
from bid_agent.services.response_matrix import _substantive_body
from bid_agent.services.score_coverage import (
    format_score,
    group_from_field_key,
    group_from_title,
    is_active_for_generation,
    parse_score_value,
)


LABELED_FACT = re.compile(
    r'(证书编号|合同编号|金额|人员姓名|身份证|手机号)[：:]\s*([^\s，。；\n]+)'
)
_PHONE = re.compile(r'(?<!\d)1[3-9]\d{9}(?!\d)')
_ID_CARD = re.compile(r'(?<!\d)\d{17}[\dXx](?!\d)')
_MONEY = re.compile(r'(?<!\d)\d[\d,]*(?:\.\d+)?\s*(?:万元|元)')
_PERSON_ROLE = re.compile(r'(项目经理|负责人|联系人)(?:为|是|[:：])?\s*([\u4e00-\u9fff]{2,4})')


def _keep_or_placeholder(value: str, corpus: str) -> str:
    return value if value and value in corpus else '【待补充】'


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
        name = match.group(2)
        if name in corpus:
            return match.group(0)
        return f'{match.group(1)}【待补充】'

    return _PERSON_ROLE.sub(replace_role, cleaned)


def _has_effective_content(body: str) -> bool:
    """Whether model output carries prose beyond blank lines, Markdown or headings."""
    cleaned_markup = clean_internal_markup_strict(body)
    if find_internal_markup_tokens(cleaned_markup):
        # Unclosed or malformed internal markup must not pass as body text.
        return False
    raw = cleaned_markup.strip()
    if not raw:
        return False
    lines: list[str] = []
    for raw_line in raw.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('```'):
            continue
        if line.startswith('#'):
            # Heading-only lines do not count as drafted body content.
            continue
        if re.fullmatch(r'[-*_~\s|:]+', line):
            continue
        lines.append(line)
    if not lines:
        return False
    cleaned = '\n'.join(lines).replace('【待补充】', '')
    cleaned = re.sub(r'(?m)^\s*(?:[-*+•]|\d+[.)])\s+', '', cleaned)
    cleaned = re.sub(r'[*_`~>#|]', '', cleaned)
    cleaned = re.sub(r'\s+', '', cleaned)
    cleaned = cleaned.strip('。，、；：-—()（）[]【】')
    return bool(cleaned)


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
                '输出 Markdown，不要代码围栏。'
            ),
        },
        {'role': 'user', 'content': base},
    ]
    raw = llm.think(messages, temperature=0, stream=False)
    cleaned = clean_internal_markup_strict(str(raw or ''))
    cleaned = scrub_unsupported_facts(cleaned, base)
    if not _has_effective_content(cleaned):
        raise ValueError(
            '模型返回空内容或无效正文（仅空白、Markdown 标记、标题或占位符），'
            '已拒绝写入并保留原有章节正文'
        )
    return cleaned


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
    section_group = group_from_title(title)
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
        if row.get('requirement_category') == 'scoring' and section_group:
            row_group = (
                group_from_field_key(row.get('requirement_field_key'))
                or group_from_title(row.get('requirement_title'))
            )
            if row_group != section_group:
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
                if item.get('category') == 'scoring' and section_group:
                    item_group = (
                        group_from_field_key(item.get('field_key'))
                        or group_from_title(item.get('title'))
                    )
                    # Do not leak another package's (or an ungrouped legacy)
                    # scoring item into a package-specific section.
                    if item_group != section_group:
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

    usable_assets = assets.list_for_project(project_id, user, usable_only=True)
    matched_assets = []
    for row in linked:
        req = {
            'category': row.get('requirement_category'),
            'title': row.get('requirement_title'),
            'normalized_value': row.get('requirement_value'),
            'raw_text': row.get('requirement_raw_text') or row.get('requirement_value'),
        }
        matched_assets.extend(enterprise_assets.match_assets_for_requirement(req, usable_assets))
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
        items_out.append({
            'id': row.get('requirement_item_id'),
            'field_key': row.get('requirement_field_key'),
            'title': row.get('requirement_title'),
            'value': _requirement_value(row),
            'category': row.get('requirement_category'),
            'response_status': row.get('response_status'),
            'quotes': quotes,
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
    """Find parsed attachment passages and add them to matched usable assets."""
    usable_by_id = {asset['id']: asset for asset in usable_assets}
    if not usable_by_id:
        return
    query_parts = [title]
    for row in linked[:4]:
        query_parts.append(str(row.get('requirement_title') or ''))
        query_parts.append(str(row.get('requirement_value') or '')[:120])
        query_parts.append(str(row.get('requirement_raw_text') or '')[:160])
    query = ' '.join(part.strip() for part in query_parts if part and part.strip())[:500]
    if not query:
        return
    try:
        hits = evidence_search.search(project_id, user, query=query, limit=24).get('hits') or []
    except Exception:  # noqa: BLE001 — evidence assembly must not fail on retrieval errors
        return
    existing_ids = {asset['id'] for asset in assets_out}
    grouped: dict[str, list[dict]] = {}
    for hit in hits:
        if hit.get('source_type') != 'enterprise_asset' or not hit.get('usable'):
            continue
        asset_id = hit.get('source_id') or hit.get('asset_id')
        asset = usable_by_id.get(asset_id)
        if not asset or asset_id is None:
            continue
        if asset_id not in existing_ids:
            assets_out.append({**asset, 'match_score': 0})
            existing_ids.add(asset_id)
        quote = str(hit.get('quote') or hit.get('text') or '').strip()
        if not quote:
            continue
        page = hit.get('page')
        entries = grouped.setdefault(asset_id, [])
        key = (page, quote[:300])
        if key in {(item.get('page'), item.get('quote', '')[:300]) for item in entries}:
            continue
        entries.append({
            'quote': quote[:500],
            'page': page,
            'section_path': hit.get('section_path') or [],
            'asset_version_id': hit.get('asset_version_id'),
            'asset_version': hit.get('asset_version'),
            'source_kind': hit.get('source_kind') or 'section',
        })
    for asset in assets_out:
        asset['evidence_quotes'] = grouped.get(asset['id'], [])[:3]


def compose_section_body(title: str, evidence: dict, *, use_llm: bool = False) -> str:
    """Turn collected evidence into Markdown body; no persistence happens here."""
    if use_llm:
        from bid_agent.services.requirement_llm_refine import build_requirement_llm, llm_configured
        if not llm_configured():
            raise ValueError('未配置 LLM_API_KEY，无法用模型成章')
        try:
            llm = build_requirement_llm(vendor='siliconflow', model_name='DeepSeek V4.1 Flash')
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


def _compose_markdown(*, title: str, evidence: dict) -> str:
    lines = [
        f'## {title}',
        '',
        '### 响应说明',
        '本章依据已确认／已映射要求与可定位原文证据起草；材料未提供的事实不作推断或编造。',
        '',
    ]
    items = evidence.get('items') or []
    if items:
        lines.extend(['### 对应要求与证据', ''])
        for index, item in enumerate(items, start=1):
            lines.append(f'{index}. **{item.get("title") or "要求"}**')
            if item.get('value'):
                lines.append(f'   - 要求摘录：{str(item["value"])[:300]}')
            quotes = item.get('quotes') or []
            if quotes:
                for quote in quotes[:3]:
                    page = f'（p.{quote["page"]}）' if quote.get('page') else ''
                    lines.append(f'   - 原文证据{page}：{quote["quote"]}')
            else:
                lines.append('   - 原文证据：暂无来源摘录，请人工核对招标文件。')
            lines.append(f'   - 响应状态：{item.get("response_status") or "uncovered"}')
        lines.append('')
    else:
        lines.extend([
            '### 对应要求与证据',
            '',
            '- 【待补充】本章尚未映射到响应矩阵条目；请先重建矩阵或手工关联要求。',
            '',
        ])

    assets_list = evidence.get('assets') or []
    lines.extend(['### 可用企业材料', ''])
    if assets_list:
        for asset in assets_list[:8]:
            version = asset.get('latest_version') or {}
            version_label = f' · 附件 v{version.get("version")}' if version.get('version') else ''
            lines.append(
                f'- {asset.get("title")}（{asset.get("category")}）{version_label}'
                + (f' · 编号 {asset.get("certificate_no")}' if asset.get('certificate_no') else '')
                + (f' · 到期 {asset.get("expires_on")}' if asset.get('expires_on') else '')
            )
            for quote in (asset.get('evidence_quotes') or [])[:2]:
                page = f'（p.{quote["page"]}）' if quote.get('page') else ''
                lines.append(f'  - 附件证据{page}：{quote.get("quote")}')
    else:
        lines.append('- 暂无已匹配且有效的企业材料；请在企业资产面板补充并关联项目。')
    return '\n'.join(lines)
