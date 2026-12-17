"""Build and maintain requirement → section response matrix (B13 draft)."""
from __future__ import annotations

import re

from bid_agent.core.identity import Principal
from bid_agent.repositories import assets, bids, requirements as requirement_repo, responses, stages
from bid_agent.services import enterprise_assets
from bid_agent.services.score_coverage import (
    compute_score_coverage,
    group_from_field_key,
    group_from_title,
    is_active_for_generation,
    scoring_matrix_from_requirements,
)
from bid_agent.services.scoring_requirements import sync_scoring_requirements

MATRIX_CATEGORIES = {'qualification', 'rejection', 'commercial', 'technical', 'scoring'}
AUTO_RESPONSE_STATUSES = {'uncovered', 'mapped', 'drafted'}
_BOILERPLATE = (
    '请在此填写本章响应要点、证据引用与企业材料对应说明。',
    '缺少企业侧事实时保留【待补充】，不要编造证书编号、金额或人员姓名。',
    '【待补充】',
)


def _substantive_body(body: str) -> bool:
    """Placeholder-only chapter text is not a drafted response."""
    text = str(body or '')
    for marker in _BOILERPLATE:
        text = text.replace(marker, '')
    lines = [
        line.strip(' \t，。；、') for line in text.splitlines()
        if line.strip() and not line.strip().startswith('#')
    ]
    return any(line for line in lines)
CATEGORY_DEFAULT_SECTION = {
    'qualification': 'qualification',
    'commercial': 'commercial',
    'technical': 'technical',
    'scoring': 'technical',
    'rejection': 'other',
}


def rebuild_matrix(bid_version_id: str, user: Principal) -> dict:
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
        for row in responses.list_for_bid(bid_version_id, user)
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

    saved = responses.replace_matrix(
        project_id=project_id,
        bid_version_id=bid_version_id,
        user=user,
        rows=rows,
    )
    return matrix_payload(bid_version_id, user, rows=saved)


def get_matrix(bid_version_id: str, user: Principal) -> dict:
    bids.get_bid_version(bid_version_id, user)  # access check
    return matrix_payload(bid_version_id, user)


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
    missing = _infer_missing(item, status=status, has_body=has_body)
    matches = enterprise_assets.match_assets_for_requirement(item, usable_assets)
    if not matches and item.get('category') in {'qualification', 'commercial'}:
        expired_hits = enterprise_assets.match_assets_for_requirement(
            item, [{**asset, 'usable': True} for asset in expired_assets],
        )
        for hit in expired_hits[:2]:
            missing.append(f'关联资产已过期不可用：{hit.get("title")}')
            status = 'missing_material' if status in {'uncovered', 'mapped'} else status
        if not expired_hits and not matches:
            missing.append('未匹配到可用企业资产')
    return {
        'response_status': status,
        'response_summary': (
            f'可用资产：{", ".join(asset.get("title") or "" for asset in matches[:3])}'
            if matches else ''
        ),
        'missing_materials': list(dict.fromkeys(missing)),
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
                'category': row.get('requirement_category'),
                'title': row.get('requirement_title'),
                'raw_text': row.get('requirement_raw_text'),
                'normalized_value': row.get('requirement_value'),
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
    )
    summary = matrix_payload(row['bid_version_id'], user)['summary']
    return {'row': row, 'summary': summary}


def matrix_payload(
    bid_version_id: str,
    user: Principal,
    *,
    rows: list[dict] | None = None,
) -> dict:
    items = rows if rows is not None else responses.list_for_bid(bid_version_id, user)
    summary = summarize(items)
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
        for row in items
        if row.get('section_group_conflict')
    ]
    return {
        'bid_version_id': bid_version_id,
        'rows': items,
        'summary': summary,
        'missing_materials': missing_materials_list(items),
        'warnings': warnings,
    }


def summarize(rows: list[dict]) -> dict:
    by_status: dict[str, int] = {}
    mandatory_total = 0
    mandatory_open = 0
    for row in rows:
        status = row.get('response_status') or 'uncovered'
        by_status[status] = by_status.get(status, 0) + 1
        if row.get('is_mandatory'):
            mandatory_total += 1
            if status in {'uncovered', 'mapped', 'missing_material'}:
                mandatory_open += 1
    return {
        'total': len(rows),
        'by_status': by_status,
        'mandatory_total': mandatory_total,
        'mandatory_open': mandatory_open,
        'coverage_rate': round(
            ((mandatory_total - mandatory_open) / mandatory_total) if mandatory_total else 1.0,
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

    default_key = CATEGORY_DEFAULT_SECTION.get(item.get('category') or '')
    item_group = ''
    if item.get('category') == 'scoring':
        item_group = group_from_field_key(item.get('field_key')) or group_from_title(item.get('title'))
    text = ' '.join(
        str(part or '')
        for part in (item.get('title'), item.get('normalized_value'), item.get('raw_text'))
    )
    tokens = _tokens(text)
    best = None
    best_score = 0.0
    for section in sections:
        title = str(section.get('title') or '')
        section_group = group_from_title(title)
        # Prohibit fuzzy matching across different bid packages.
        if item_group and section_group and item_group != section_group:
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
        return section_by_key[default_key]
    return None


def _requirement_group(item: dict) -> str:
    group = group_from_field_key(item.get('field_key')) or group_from_title(item.get('title'))
    return re.sub(r'\s+', '', str(group or ''))


def _section_conflicts(item: dict, section: dict | None) -> bool:
    if not section:
        return False
    item_group = _requirement_group(item)
    section_group = re.sub(r'\s+', '', str(group_from_title(section.get('title')) or ''))
    return bool(item_group and section_group and item_group != section_group)


def _is_mandatory(item: dict) -> bool:
    category = item.get('category')
    if category in {'qualification', 'rejection', 'scoring'}:
        return True
    text = f'{item.get("title") or ""} {item.get("normalized_value") or ""} {item.get("raw_text") or ""}'
    markers = ('★', '▲', '必须', '应当', '不得', '严禁', '实质性', '废标', '否决')
    return any(token in text for token in markers)


def _infer_missing(item: dict, *, status: str, has_body: bool) -> list[str]:
    missing: list[str] = []
    if status == 'uncovered':
        missing.append('待映射响应章节')
    elif status == 'mapped' and not has_body:
        missing.append('章节正文待补充')
    category = item.get('category')
    title = item.get('title') or item.get('field_key') or '要求'
    if category == 'qualification':
        missing.append(f'企业资质／证明材料：{title}')
    elif category == 'commercial':
        text = f'{item.get("title") or ""} {item.get("raw_text") or ""}'
        if any(token in text for token in ('业绩', '合同', '案例')):
            missing.append(f'业绩／合同证明：{title}')
    return list(dict.fromkeys(missing))


def _tokens(text: str) -> set[str]:
    raw = text or ''
    parts = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}', raw)
    tokens = {part.lower() for part in parts}
    for match in re.finditer(r'第\s*([0-9一二三四五六七八九十百]+)\s*包', raw):
        tokens.add(f'package:{match.group(1)}')
    return tokens


def _overlap(left: set[str], right: set[str]) -> float:
    if not left or not right:
        return 0.0
    return len(left & right) / max(len(left), 1)
