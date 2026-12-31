"""Build and maintain requirement → section response matrix (B13 draft)."""
from __future__ import annotations

import re

from bid_agent.core.body_validity import has_substantive_content
from bid_agent.core.identity import Principal
from bid_agent.core.waivers import item_view_from_row, validate_waiver
from bid_agent.core.package_scope import (
    SCOPE_GENERAL,
    package_tokens,
    requirement_scope,
    section_allows_scope,
    section_conflicts_scope,
    section_scope_info,
)
from bid_agent.core.proof_materials import (
    has_evidence_attachment,
    material_coverage,
    required_materials_for_text,
)
from bid_agent.repositories import assets, bids, requirements as requirement_repo, responses, stages
from bid_agent.services import enterprise_assets
from bid_agent.services.score_coverage import (
    clause_chapter,
    compute_score_coverage,
    group_from_field_key,
    group_from_title,
    is_active_for_generation,
    scoring_matrix_from_requirements,
)
from bid_agent.services.scoring_requirements import sync_scoring_requirements

MATRIX_CATEGORIES = {'qualification', 'rejection', 'commercial', 'technical', 'scoring'}
AUTO_RESPONSE_STATUSES = {'uncovered', 'mapped', 'drafted'}
def _substantive_body(body: str) -> bool:
    """Placeholder-only chapter text is not a drafted response."""
    return has_substantive_content(body)
CATEGORY_DEFAULT_SECTION = {
    'qualification': 'qualification',
    'commercial': 'commercial',
    'technical': 'technical',
    'scoring': 'technical',
    'rejection': 'other',
}


def rebuild_matrix(bid_version_id: str, user: Principal, *, include_orphans: bool = True) -> dict:
    bid = bids.get_bid_version(bid_version_id, user)
    project_id = bid['project_id']
    stages.ensure_project_exists(project_id, user)
    stages.require_passed(project_id, 'outline', user)

    version_id = bid.get('document_version_id')
    if not version_id:
        raise ValueError('标书版本未关联文档版本，无法构建响应矩阵')

    extractor = requirement_repo.latest_extractor_version(version_id, user)
    synced = sync_scoring_requirements(
        project_id=project_id, document_version_id=version_id, user=user,
    )
    if synced is not None:
        items = synced
    else:
        items = requirement_repo.list_for_version(
            version_id, user, extractor_version=extractor,
        )
    eligible = [
        item for item in items
        if item.get('category') in MATRIX_CATEGORIES
        and is_active_for_generation(item)
    ]
    sections = bid.get('sections') or []
    section_by_key = {str(item.get('section_key') or ''): item for item in sections}
    section_by_id = {str(item.get('id') or ''): item for item in sections}
    score_map = _score_section_keys(eligible, sections, bid.get('score_coverage') or {})
    linked_assets = assets.list_for_project(project_id, user, usable_only=False)
    usable_assets = [item for item in linked_assets if item.get('usable')]
    expired_assets = [item for item in linked_assets if item.get('status') == 'expired' or item.get('expired')]
    existing_by_req = {
        row['requirement_item_id']: row
        for row in responses.list_for_bid(bid_version_id, user, include_orphans=False)
    }

    rows: list[dict] = []
    for item in eligible:
        suggested = _suggest_section(item, sections, section_by_key, score_map)
        section, link_source = _resolve_effective_section(
            item,
            suggested,
            existing_by_req.get(item['id']),
            section_by_id,
        )
        computed = _compute_response_fields(
            item,
            section,
            usable_assets=usable_assets,
            expired_assets=expired_assets,
        )
        rows.append({
            'requirement_item_id': item['id'],
            'section_id': (section or {}).get('id'),
            'section_link_source': link_source,
            'response_status': computed['response_status'],
            'is_mandatory': _is_mandatory(item),
            'response_summary': computed['response_summary'],
            'missing_materials': computed['missing_materials'],
            'notes': '',
        })

    responses.replace_matrix(
        project_id=project_id,
        bid_version_id=bid_version_id,
        user=user,
        rows=rows,
    )
    return matrix_payload(bid_version_id, user, include_orphans=include_orphans)


def get_matrix(bid_version_id: str, user: Principal, *, include_orphans: bool = True) -> dict:
    bids.get_bid_version(bid_version_id, user)  # access check
    return matrix_payload(bid_version_id, user, include_orphans=include_orphans)


def _resolve_effective_section(
    item: dict,
    suggested: dict | None,
    previous: dict | None,
    section_by_id: dict[str, dict],
) -> tuple[dict | None, str]:
    """Pick the final section before status/missing materials are computed.

    - manual links are kept; a package conflict stays and is surfaced as warning;
    - auto links follow the freshly computed suggestion so old auto-matching
      errors are corrected;
    - legacy links (created before provenance tracking) are preserved unless
      they carry an explicit cross-package conflict.
    """
    if suggested and _section_conflicts(item, suggested):
        suggested = None
    if not previous:
        return suggested, 'auto'
    source = previous.get('section_link_source')
    previous_section = (
        section_by_id.get(str(previous.get('section_id') or ''))
        if previous.get('section_id') else None
    )
    if source == 'manual':
        if previous.get('section_id') and previous_section:
            return previous_section, 'manual'
        if previous.get('section_id'):
            return suggested, 'auto'
        return None, 'manual'
    if previous_section and not suggested and not _section_conflicts(item, previous_section):
        # No scope-compatible auto target exists (e.g. historical clause linked
        # to an untagged chapter).  Dropping the link here would silently lose
        # the requirement from the matrix and every future generation; keep the
        # existing chapter as a legacy link so the scope warning stays visible
        # and humans can confirm or move it.
        return previous_section, 'legacy'
    if source == 'legacy' and previous_section:
        if _section_conflicts(item, previous_section):
            return suggested, 'auto'
        return previous_section, 'legacy'
    return suggested, 'auto'


def _compute_response_fields(
    item: dict,
    section: dict | None,
    *,
    usable_assets: list[dict],
    expired_assets: list[dict],
) -> dict:
    has_body = _substantive_body((section or {}).get('body_markdown') or '')
    if section and has_body:
        status = 'drafted'
    elif section:
        status = 'mapped'
    else:
        status = 'uncovered'
    matches_all = enterprise_assets.match_assets_for_requirement(item, usable_assets)
    matches = [asset for asset in matches_all if has_evidence_attachment(asset)]
    metadata_only = [asset for asset in matches_all if not has_evidence_attachment(asset)]
    missing = _infer_missing(
        item, status=status, has_body=has_body, has_matches=bool(matches),
    )
    category = item.get('category')
    expired_hits: list[dict] = []
    if not matches and category in {'qualification', 'commercial'}:
        expired_hits = enterprise_assets.match_assets_for_requirement(
            item, [{**asset, 'usable': True} for asset in expired_assets],
        )
        for hit in expired_hits[:2]:
            missing.append(f'关联资产已过期不可用：{hit.get("title")}')
            status = 'missing_material' if status in {'uncovered', 'mapped'} else status
    text = ' '.join(str(item.get(key) or '') for key in ('title', 'normalized_value', 'raw_text'))
    proof_materials = []
    for spec in required_materials_for_text(text):
        supported = bool(material_coverage(matches, spec, requirement_scope(item)))
        proof_materials.append({'label': spec['label'], 'matched': supported})
        if not supported:
            missing.append(f'待补证明材料：{spec["label"]}')
    if not matches and metadata_only:
        missing.append(
            '关联资产仅有元数据未上传附件：'
            + '、'.join(str(a.get('title') or '') for a in metadata_only[:3])
        )
    if not matches and not proof_materials and not expired_hits and not metadata_only and category in {'qualification', 'commercial'}:
        missing.append('未匹配到可用企业资产')
    return {
        'response_status': status,
        'response_summary': (
            f'可用资产：{", ".join(asset.get("title") or "" for asset in matches[:3])}'
            if matches else ''
        ),
        'missing_materials': list(dict.fromkeys(missing)),
        'proof_materials': proof_materials,
    }


def update_row(
    response_id: str,
    user: Principal,
    *,
    response_status: str | None = None,
    section_id: str | None = None,
    clear_section: bool = False,
    response_summary: str | None = None,
    missing_materials: list[str] | None = None,
    notes: str | None = None,
    deviation_status: str | None = None,
    deviation_description: str | None = None,
    is_mandatory: bool | None = None,
    expected_updated_at: str | None = None,
    confirm_deviation: bool = False,
) -> dict:
    row = responses.get_response(response_id, user)
    derived_status = None
    derived_missing = None
    section_changed = clear_section or section_id is not None
    manual_status = bool(
        row.get('manual_fields') is not None and 'response_status' in row['manual_fields']
    )
    explicit_status_change = (
        response_status is not None and response_status != row.get('response_status')
    )
    if (
        section_changed
        and not explicit_status_change
        and not manual_status
        and row.get('response_status') in AUTO_RESPONSE_STATUSES
    ):
        bid = bids.get_bid_version(row['bid_version_id'], user)
        section_by_id = {str(item.get('id') or ''): item for item in bid.get('sections') or []}
        target_section = None if clear_section else section_by_id.get(str(section_id or ''))
        if clear_section or target_section is not None:
            requirement = {
                'id': row.get('requirement_item_id'),
                'field_key': row.get('requirement_field_key'),
                'category': row.get('requirement_category'),
                'title': row.get('requirement_title'),
                'raw_text': row.get('requirement_raw_text'),
                'normalized_value': row.get('requirement_value'),
                'source_refs': row.get('requirement_source_refs') or [],
            }
            linked_assets = assets.list_for_project(row['project_id'], user, usable_only=False)
            usable_assets = [item for item in linked_assets if item.get('usable')]
            expired_assets = [
                item for item in linked_assets
                if item.get('status') == 'expired' or item.get('expired')
            ]
            computed = _compute_response_fields(
                requirement,
                target_section,
                usable_assets=usable_assets,
                expired_assets=expired_assets,
            )
            derived_status = computed['response_status']
            derived_missing = computed['missing_materials']
    row = responses.update_response(
        response_id,
        user,
        response_status=response_status,
        section_id=section_id,
        clear_section=clear_section,
        response_summary=response_summary,
        missing_materials=missing_materials,
        notes=notes,
        deviation_status=deviation_status,
        deviation_description=deviation_description,
        is_mandatory=is_mandatory,
        derived_status=derived_status,
        derived_missing_materials=derived_missing,
        expected_updated_at=expected_updated_at,
        confirm_deviation=confirm_deviation,
    )
    summary = matrix_payload(row['bid_version_id'], user)['summary']
    return {'row': row, 'summary': summary}


def matrix_payload(
    bid_version_id: str,
    user: Principal,
    *,
    rows: list[dict] | None = None,
    include_orphans: bool = True,
) -> dict:
    """Build matrix payload with traceable ``rows`` and active-only metrics.

    Default ``rows`` keeps preserved manual rows for rejected/conflict/stale
    requirements traceable (tagged ``is_orphan=True``) as contracted by
    ``list_for_bid``; pass ``include_orphans=False`` (or API ``?include_orphans=false``)
    for strictly active rows. ``summary``, ``missing_materials`` and ``warnings``
    are ALWAYS computed from active rows only so rejected/historical rows never
    inflate mandatory_open, rates or pending material lists. When ``rows`` is
    supplied by snapshot callers (Word export), metrics use that snapshot only and
    never re-read mutable tables.
    """
    if rows is not None:
        all_rows = [dict(row) for row in rows]
        active_items = [row for row in all_rows if is_active_for_generation(row)]
    else:
        active_items = [
            dict(row)
            for row in responses.list_for_bid(bid_version_id, user, include_orphans=False)
        ]
        all_rows = (
            [dict(row) for row in responses.list_for_bid(bid_version_id, user, include_orphans=True)]
            if include_orphans
            else [dict(row) for row in active_items]
        )
    active_req_ids = {row.get('requirement_item_id') for row in active_items}
    for row in all_rows:
        row['is_orphan'] = row.get('requirement_item_id') not in active_req_ids
    result_rows = all_rows if include_orphans else [row for row in all_rows if not row['is_orphan']]

    summary = summarize(active_items)
    warnings = [
        {
            'code': 'section_group_conflict',
            'response_id': row.get('id'),
            'requirement_item_id': row.get('requirement_item_id'),
            'requirement_title': row.get('requirement_title'),
            'section_title': row.get('section_title'),
            'section_link_source': row.get('section_link_source'),
            'message': row.get('section_link_warning'),
        }
        for row in active_items
        if row.get('section_group_conflict')
    ]
    warnings.extend(
        {
            'code': 'section_scope_pending',
            'response_id': row.get('id'),
            'requirement_item_id': row.get('requirement_item_id'),
            'requirement_title': row.get('requirement_title'),
            'section_title': row.get('section_title'),
            'section_link_source': row.get('section_link_source'),
            'message': row.get('section_link_warning'),
        }
        for row in active_items
        if row.get('section_link_pending_scope')
        and not row.get('section_group_conflict')
    )
    return {
        'bid_version_id': bid_version_id,
        'rows': result_rows,
        'summary': summary,
        'missing_materials': missing_materials_list(active_items),
        'warnings': warnings,
    }


def summarize(rows: list[dict]) -> dict:
    """Separate mapping, draft, formal-response and evidence readiness rates.

    A ``drafted`` row is *mapped/drafted*, not a formally closed response:
    showing a single “coverage 100%” while mandatory high-risk findings remain
    misleads operators.  ``evidence_sufficient_rate`` here is a matrix-level
    readiness proxy (formal response + valid body + no missing materials or
    section conflict); asset-level proof sufficiency is evaluated separately by
    the offline quality metrics and review checks.
    """
    by_status: dict[str, int] = {}
    mandatory_total = 0
    mandatory_open = 0
    section_mapped = 0
    draft_covered = 0
    formal_responded = 0
    evidence_sufficient = 0
    for row in rows:
        status = row.get('response_status') or 'uncovered'
        by_status[status] = by_status.get(status, 0) + 1
        if row.get('section_id'):
            section_mapped += 1
        if status in {'drafted', 'responded', 'waived'}:
            draft_covered += 1
        formal_valid = (
            status == 'responded'
            and not row.get('formal_body_problem')
            and bool(row.get('section_has_body'))
        )
        if formal_valid:
            formal_responded += 1
        evidence_ready = (
            formal_valid
            and not (row.get('missing_materials') or [])
            and not row.get('section_group_conflict')
        )
        if evidence_ready:
            evidence_sufficient += 1
        if row.get('is_mandatory'):
            mandatory_total += 1
            waiver_valid = False
            if status == 'waived':
                waiver_valid, _reasons = validate_waiver(item_view_from_row(row), row)
            formally_closed = (
                evidence_ready
                or (status == 'waived' and bool(waiver_valid) and not row.get('section_group_conflict'))
            )
            if not formally_closed:
                mandatory_open += 1
    total = len(rows)

    def _rate(count: int) -> float:
        return round((count / total) if total else 1.0, 4)

    legacy_open = sum(
        1 for row in rows
        if row.get('is_mandatory')
        and (row.get('response_status') or 'uncovered') in {'uncovered', 'mapped', 'missing_material'}
    )
    return {
        'total': total,
        'by_status': by_status,
        'mandatory_total': mandatory_total,
        'mandatory_open': mandatory_open,
        'section_mapped_count': section_mapped,
        'section_mapping_rate': _rate(section_mapped),
        'draft_coverage_count': draft_covered,
        'draft_coverage_rate': _rate(draft_covered),
        'formal_response_count': formal_responded,
        'formal_response_rate': _rate(formal_responded),
        'evidence_sufficient_count': evidence_sufficient,
        'evidence_sufficient_rate': _rate(evidence_sufficient),
        # Legacy draft/mapping coverage kept for API compatibility; new UI
        # surfaces consume the split rates above.
        'coverage_rate': round(
            ((mandatory_total - legacy_open) / mandatory_total) if mandatory_total else 1.0,
            4,
        ),
    }


def missing_materials_list(rows: list[dict]) -> list[dict]:
    result = []
    for row in rows:
        materials = row.get('missing_materials') or []
        status = row.get('response_status')
        if status == 'missing_material' or materials or (
            row.get('is_mandatory') and status in {'uncovered', 'mapped'}
        ):
            category = row.get('requirement_category')
            result.append({
                'response_id': row.get('id'),
                'requirement_item_id': row.get('requirement_item_id'),
                'requirement_title': row.get('requirement_title'),
                'category': category,
                'requirement_category': category,
                'section_id': row.get('section_id'),
                'section_key': row.get('section_key'),
                'is_mandatory': bool(row.get('is_mandatory')),
                'response_status': status,
                'section_title': row.get('section_title'),
                'materials': materials or (
                    ['待映射响应章节'] if status == 'uncovered'
                    else ['章节正文待补充'] if status == 'mapped'
                    else []
                ),
            })
    return result


def _score_section_keys(
    items: list[dict],
    sections: list[dict],
    score_coverage: dict | None = None,
) -> dict[str, str]:
    valid_keys = {str(section.get('section_key') or '') for section in sections}
    by_req: dict[str, str] = {}
    coverage = score_coverage or {}
    requirement_mapping = coverage.get('requirement_mapping') or {}
    for req_id, section_key in requirement_mapping.items():
        if req_id and str(section_key) in valid_keys:
            by_req[str(req_id)] = str(section_key)
    field_key_mapping = coverage.get('field_key_mapping') or {}
    for item in items:
        if item.get('category') != 'scoring':
            continue
        req_id = str(item.get('id') or '')
        if not req_id or req_id in by_req:
            continue
        field_key = str(item.get('field_key') or '')
        section_key = field_key_mapping.get(field_key)
        if section_key and str(section_key) in valid_keys:
            by_req[req_id] = str(section_key)
    # Legacy bid versions have no persisted identity mapping; fall back to
    # package-aware title matching for only the requirements still unmapped.
    rows = scoring_matrix_from_requirements(items)
    fallback = compute_score_coverage(rows, sections)
    mapping = fallback.get('mapping') or {}
    for row in rows:
        req_id = str(row.get('requirement_item_id') or '')
        if not req_id or req_id in by_req:
            continue
        key = mapping.get(row.get('item') or '')
        if key and str(key) in valid_keys:
            by_req[req_id] = str(key)
    return by_req


def _suggest_section(
    item: dict,
    sections: list[dict],
    section_by_key: dict[str, dict],
    score_map: dict[str, str],
) -> dict | None:
    req_id = str(item.get('id') or '')
    if req_id in score_map and score_map[req_id] in section_by_key:
        return section_by_key[score_map[req_id]]

    target = clause_chapter(item)
    if target and target[1] in section_by_key:
        section = section_by_key[target[1]]
        if section_allows_scope(requirement_scope(item), section_scope_info(section['title'])):
            return section
    default_key = CATEGORY_DEFAULT_SECTION.get(item.get('category') or '')
    scope_info = requirement_scope(item)
    text = ' '.join(
        str(part or '')
        for part in (item.get('title'), item.get('normalized_value'), item.get('raw_text'))
    )
    tokens = _tokens(text)
    best = None
    best_score = 0.0
    for section in sections:
        title = str(section.get('title') or '')
        if not section_allows_scope(scope_info, section_scope_info(title)):
            continue
        score = _overlap(tokens, _tokens(title))
        if default_key and section.get('section_key') == default_key:
            score = max(score, 0.35)
        if item.get('title') and str(item['title']) in title:
            score = max(score, 0.85)
        if score > best_score:
            best_score = score
            best = section
    if best_score >= 0.3:
        return best
    if default_key and default_key in section_by_key:
        default_section = section_by_key[default_key]
        if section_allows_scope(
            scope_info, section_scope_info(default_section.get('title') or ''),
        ):
            return default_section
    if scope_info.get('scope') == SCOPE_GENERAL:
        # General clauses belong in an explicitly general chapter; never fall
        # back to an untagged section whose scope is unknown.
        for section in sections:
            info = section_scope_info(section.get('title') or '')
            if info.get('scope') == SCOPE_GENERAL:
                return section
    return None


def _requirement_group(item: dict) -> str:
    info = requirement_scope(item)
    if info.get('packages'):
        return ','.join(info['packages'])
    if info.get('scope') == 'general':
        return '通用'
    if info.get('scope') == 'unknown':
        return '范围待确认'
    return re.sub(r'\s+', '', str(group_from_field_key(item.get('field_key')) or ''))


def _section_conflicts(item: dict, section: dict | None) -> bool:
    if not section:
        return False
    return section_conflicts_scope(
        requirement_scope(item), section_scope_info(section.get('title')),
    )


def _is_mandatory(item: dict) -> bool:
    category = item.get('category')
    # Scoring criteria are tracked by score coverage, not mandatory closed-loop status.
    if category == 'scoring':
        return False
    if category in {'qualification', 'rejection'}:
        return True
    text = f'{item.get("title") or ""} {item.get("normalized_value") or ""} {item.get("raw_text") or ""}'
    markers = ('★', '▲', '必须', '应当', '不得', '严禁', '实质性', '废标', '否决')
    return any(token in text for token in markers)


_PERFORMANCE_PROOF_TOKENS = (
    '业绩', '类似项目', '同类项目', '中标通知书', '成交通知书', '验收证明', '验收报告',
    '合同复印件', '合同扫描件', '合同副本', '合同原件', '采购合同', '供货合同',
    '合同及发票', '合同和发票', '项目合同', '服务合同', '合同关键页',
)


def _requires_performance_contract_proof(text: str) -> bool:
    """Only explicit performance/contract-proof demands trigger this missing item.

    Generic uses of the word “合同” (合同金额、合同签订、履约保证金、合同双方
    权利义务等) are contract terms, not requests for a past-performance proof.
    """
    return any(token in str(text or '') for token in _PERFORMANCE_PROOF_TOKENS)


def _infer_missing(
    item: dict, *, status: str, has_body: bool, has_matches: bool = False,
) -> list[str]:
    missing: list[str] = []
    if status == 'uncovered':
        missing.append('待映射响应章节')
    elif status == 'mapped' and not has_body:
        missing.append('章节正文待补充')
    category = item.get('category')
    title = item.get('title') or item.get('field_key') or '要求'
    if not has_matches and category == 'qualification':
        missing.append(f'企业资质／证明材料：{title}')
    elif not has_matches and category == 'commercial':
        text = f'{item.get("title") or ""} {item.get("raw_text") or ""}'
        if _requires_performance_contract_proof(text):
            missing.append(f'业绩／合同证明：{title}')
    return list(dict.fromkeys(missing))


def _tokens(text: str) -> set[str]:
    raw = text or ''
    parts = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}', raw)
    tokens = {part.lower() for part in parts}
    for token in package_tokens(raw):
        tokens.add(f'package:{token}')
    return tokens


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / max(len(left), 1)
