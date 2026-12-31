"""Read-only bid analysis views: scoring plan, qualification/rejection risk list, material gaps.

All three views are derived from persisted requirements, outline sections, the
response matrix and linked enterprise assets; no new tables are introduced.
"""
from __future__ import annotations

import re

from bid_agent.core.identity import Principal
from bid_agent.core.package_scope import (
    requirement_scope,
    section_allows_scope,
    section_conflicts_scope,
    section_scope_info,
)
from bid_agent.core.proof_materials import has_evidence_attachment
from bid_agent.repositories import assets, bids, requirements as requirement_repo, responses
from bid_agent.services import enterprise_assets, scoring_requirements
from bid_agent.core.body_validity import has_substantive_content as _substantive_body
from bid_agent.services.score_coverage import (
    format_score,
    parse_score_value,
)
from bid_agent.services.scoring_table import (
    extract_proof_requirements,
    parse_tiers,
    scoring_items_from_blocks,
)

_RISK_MATERIAL_RULES = (
    (('营业执照', '法人', '登记证书'), '营业执照／法人登记证明'),
    (('信用中国', '信用记录', '失信', '重大税收违法'), '信用中国查询截图或信用承诺函'),
    (('财务', '审计', '纳税', '社保'), '财务审计报告／纳税及社保证明'),
    (('业绩', '合同', '案例', '类似项目'), '类似项目合同及验收证明'),
    (('人员', '项目经理', '团队', '职称'), '人员证书、劳动合同及社保证明'),
    (('认证', 'ISO', 'ITSS', '资质', '许可', '证书'), '有效资质／认证／许可证书'),
    (('保证金',), '投标保证金缴纳凭证'),
    (('联合体',), '联合体协议（如适用）'),
    (('签字', '盖章', '密封', '签署'), '签字盖章及密封要求核对'),
    (('最高限价', '报价', '超过预算'), '报价表与最高限价核对'),
    (('暗标',), '暗标格式检查（不得出现企业标识）'),
    (('分包', '转包'), '分包意向及分包方资质（如适用）'),
)

_SCORING_GAP_TODO = {
    'missing_material': '补齐缺失／过期证明材料后核验',
    'unlinked': '在目录中补充对应评分章节',
    'section_empty': '起草对应评分章节',
    'no_evidence': '未匹配到可用企业材料，确认是否引用方案或人工补充',
    'drafted': '章节已起草，按评分档次完善细节',
}
_RISK_ACTION = {
    'matched': '已匹配可用企业材料，核对章节响应与证书有效期',
    'responded': '已人工响应／豁免，保留决策记录',
    'expired_material': '关联材料已过期，上传有效版本或取消关联',
    'missing': '缺少对应证明材料，请补齐',
    'pending': '核对是否需要证明材料并关联企业资产',
}
_GAP_PRIORITY = {'high': 0, 'medium': 1, 'low': 2}


def _dedupe(items: list[str]) -> list[str]:
    return list(dict.fromkeys(item for item in items if item))


def _item_text(item: dict) -> str:
    return ' '.join(
        str(part or '')
        for part in (item.get('title'), item.get('normalized_value'), item.get('raw_text'))
    ).strip()


def _load_parsed_blocks(version_id: str | None, user: Principal) -> list[dict]:
    return scoring_requirements.load_parsed_blocks(version_id, user)


def _load_context(bid_version_id: str, user: Principal) -> dict:
    bid = bids.get_bid_version(bid_version_id, user)
    project_id = bid['project_id']
    version_id = bid.get('document_version_id')
    items: list[dict] = []
    if version_id:
        extractor = requirement_repo.latest_extractor_version(version_id, user)
        items = requirement_repo.list_for_version(
            version_id, user, extractor_version=extractor,
        )
    matrix_rows = responses.list_for_bid(bid_version_id, user, include_orphans=False)
    linked_assets = assets.list_for_project(project_id, user, usable_only=False)
    usable_assets = [asset for asset in linked_assets if asset.get('usable')]
    expired_assets = [
        asset for asset in linked_assets
        if asset.get('status') == 'expired' or asset.get('expired')
    ]
    sections = bid.get('sections') or []
    return {
        'bid': bid,
        'project_id': project_id,
        'document_version_id': version_id,
        'items': items,
        'parsed_blocks': _load_parsed_blocks(version_id, user),
        'row_by_req': {row['requirement_item_id']: row for row in matrix_rows},
        'sections': sections,
        'section_by_id': {section['id']: section for section in sections},
        'linked_assets': linked_assets,
        'usable_assets': usable_assets,
        'expired_assets': expired_assets,
        'score_coverage': bid.get('score_coverage') or {},
        'score_mapping': (bid.get('score_coverage') or {}).get('mapping') or {},
        'section_by_key': {
            str(section.get('section_key') or ''): section for section in sections
        },
    }


def _requirement_group(item: dict) -> str:
    info = requirement_scope(item)
    packages = list(info.get('packages') or [])
    if packages:
        return ','.join(packages)
    if info.get('scope') == 'general':
        return '通用'
    if info.get('scope') == 'unknown':
        return '范围待确认'
    return ''.join(str(info.get('package_label') or '').split())


def _section_group_conflict(item: dict, section: dict | None) -> bool:
    if not section:
        return False
    return section_conflicts_scope(
        requirement_scope(item), section_scope_info(section.get('title')),
    )


def _resolve_section(item: dict, row: dict | None, ctx: dict) -> dict | None:
    if row and row.get('section_id'):
        section = ctx['section_by_id'].get(row['section_id'])
        # A persisted row link that clearly crosses package groups is an old
        # auto-mapping error; never let it override identity mapping below.
        if section and not _section_group_conflict(item, section):
            return section
    coverage = ctx.get('score_coverage') or {}
    item_id = str(item.get('id') or '')
    field_key = str(item.get('field_key') or '')
    key = None
    if item_id:
        key = (coverage.get('requirement_mapping') or {}).get(item_id)
    if not key and field_key:
        key = (coverage.get('field_key_mapping') or {}).get(field_key)
    if not key:
        key = ctx['score_mapping'].get(item.get('title') or '')
    section = (ctx.get('section_by_key') or {}).get(str(key or ''))
    if section:
        return section
    title = (item.get('title') or '').strip()
    if title:
        item_scope = requirement_scope(item)
        for candidate in ctx['sections']:
            candidate_title = candidate.get('title') or ''
            if not section_allows_scope(item_scope, section_scope_info(candidate_title)):
                continue
            if title in candidate_title:
                return candidate
    return None


def _asset_brief(asset: dict) -> dict:
    return {
        'id': asset.get('id'),
        'title': asset.get('title'),
        'category': asset.get('category'),
        'certificate_no': asset.get('certificate_no'),
        'expires_on': asset.get('expires_on'),
        'usable': bool(asset.get('usable')),
        'status': asset.get('status'),
        'match_score': asset.get('match_score'),
    }


def _match_assets(item: dict, ctx: dict) -> tuple[list[dict], list[dict]]:
    proof_assets = [
        asset for asset in ctx['usable_assets'] if has_evidence_attachment(asset)
    ]
    usable = enterprise_assets.match_assets_for_requirement(item, proof_assets)
    if usable:
        return usable, []
    expired_candidates = [{**asset, 'usable': True} for asset in ctx['expired_assets']]
    expired = enterprise_assets.match_assets_for_requirement(item, expired_candidates)
    return [], expired


def _metadata_only_matches(item: dict, ctx: dict) -> list[dict]:
    metadata_assets = [
        asset for asset in ctx['usable_assets'] if not has_evidence_attachment(asset)
    ]
    return enterprise_assets.match_assets_for_requirement(item, metadata_assets)


def _required_materials_for_risk(item: dict) -> list[str]:
    text = _item_text(item)
    hits = [
        label for tokens, label in _RISK_MATERIAL_RULES
        if any(token in text for token in tokens)
    ]
    if not hits:
        title = (item.get('title') or '条款').strip()
        hits = [f'{title}：按招标原文核对所需证明材料']
    return _dedupe(hits)


def _build_scoring_row(
    ctx: dict,
    *,
    requirement_item_id,
    title: str,
    max_score: float | None,
    score_text: str,
    criteria_raw: str,
    tiers: list[dict],
    proofs: list[str],
    review_status: str,
    source_refs: list[dict],
    probe_item: dict,
    row: dict | None,
    section: dict | None,
    extra: dict | None = None,
) -> dict:
    section_has_body = bool(section and _substantive_body(section.get('body_markdown') or ''))
    matches, expired = _match_assets(probe_item, ctx)
    response_status = (row or {}).get('response_status') or ('mapped' if section else 'uncovered')
    missing_materials: list[str] = []
    if response_status == 'missing_material':
        gap_status = 'missing_material'
        missing_materials.extend((row or {}).get('missing_materials') or ['已标记缺少材料'])
    elif not section:
        gap_status = 'unlinked'
        missing_materials.append('待映射对应评分章节')
    elif not section_has_body:
        gap_status = 'section_empty'
        missing_materials.append('评分章节正文待起草')
    elif proofs and not matches:
        gap_status = 'no_evidence'
        missing_materials.extend(proofs)
        if expired:
            missing_materials.append('关联资产已过期不可用：' + '、'.join(a.get('title') or '' for a in expired[:2]))
        else:
            missing_materials.append('未匹配到可用企业资产')
    else:
        gap_status = 'drafted'
    if expired and gap_status != 'missing_material':
        gap_status = 'missing_material'
        missing_materials.append('关联资产已过期不可用：' + '、'.join(a.get('title') or '' for a in expired[:2]))
    if matches:
        missing_materials = [m for m in missing_materials if '未匹配到可用企业资产' not in m]
    result = {
        'requirement_item_id': requirement_item_id,
        'title': title,
        'max_score': max_score,
        'score_text': score_text,
        'criteria_raw': criteria_raw[:1200],
        'tiers': tiers,
        'proof_requirements': proofs,
        'section_id': (section or {}).get('id'),
        'section_title': (section or {}).get('title'),
        'section_key': (section or {}).get('section_key'),
        'section_has_body': section_has_body,
        'response_status': response_status,
        'asset_matches': [_asset_brief(a) for a in matches],
        'expired_matches': [_asset_brief(a) for a in expired],
        'missing_materials': _dedupe(missing_materials),
        'gap_status': gap_status,
        'todo': _SCORING_GAP_TODO.get(gap_status, ''),
        'review_status': review_status,
        'source_refs': source_refs,
    }
    if extra:
        result.update(extra)
    return result


def _score_from_value(value: str | None) -> float | None:
    return parse_score_value(value)


def _scoring_row(item: dict, ctx: dict) -> dict:
    row = ctx['row_by_req'].get(item['id'])
    section = _resolve_section(item, row, ctx)
    raw_text = item.get('raw_text') or item.get('normalized_value') or ''
    raw_score = parse_score_value(item.get('raw_text'))
    if raw_score is None:
        raw_score = parse_score_value(item.get('title'))
    normalized_score = parse_score_value(item.get('normalized_value'))
    max_score = normalized_score if normalized_score is not None else raw_score
    confirmed_value_text = (item.get('normalized_value') or '').strip()
    score_text = (
        format_score(max_score) if max_score is not None else confirmed_value_text
    )
    human_confirmed = item.get('review_status') == 'confirmed'
    return _build_scoring_row(
        ctx,
        requirement_item_id=item['id'],
        title=(item.get('title') or '评分项').strip(),
        max_score=max_score,
        score_text=score_text,
        criteria_raw=raw_text,
        tiers=parse_tiers(raw_text, max_score),
        proofs=extract_proof_requirements(_item_text(item)),
        review_status=item.get('review_status') or 'draft',
        source_refs=item.get('source_refs') or [],
        probe_item=item,
        row=row,
        section=section,
        extra={
            'id': f"req:{item['id']}",
            'field_key': item.get('field_key'),
            'source': 'requirement',
            'original_max_score': raw_score,
            'original_score_text': format_score(raw_score),
            'score_source': 'human_confirmed' if human_confirmed else 'requirement',
            'human_confirmed_value': confirmed_value_text if human_confirmed else None,
            'human_adjusted': bool(
                human_confirmed and raw_score is not None and max_score is not None
                and abs(float(max_score) - float(raw_score)) > 1e-9
            ),
        },
    )


def _norm_title(text: str) -> str:
    return re.sub(r'\s+', '', text or '')


def _group_conflict(candidate_title: str, group: str) -> bool:
    """True when candidate title is qualified with a different package group."""
    if not group:
        return False
    info = requirement_scope({
        'field_key': f'score:{group}:legacy',
        'title': candidate_title,
        'category': 'scoring',
    })
    candidate_scope = section_scope_info(candidate_title)
    if candidate_scope.get('scope') not in {'single', 'multi'}:
        return False
    return not section_allows_scope(info, candidate_scope) and bool(
        set(info.get('packages') or [])
    )


def _match_table_requirement(
    entry: dict,
    ctx: dict,
    *,
    field_key: str | None = None,
    used: set[str] | None = None,
) -> dict | None:
    """Match a parsed scoring entry to a persisted scoring requirement.

    Exact ``field_key`` matches win; title matching is a fallback limited to a
    single unused candidate whose package group does not conflict, so equal
    titles across packages never collapse onto one requirement item. Rejected
    items participate so their identity is kept and the rejection is respected
    instead of re-surfacing the parsed entry as a fresh draft.
    """
    used = used if used is not None else set()
    req_items = sorted(
        [
            item for item in ctx['items']
            if item.get('category') == 'scoring'
        ],
        key=lambda item: 0 if item.get('review_status') in {'confirmed', 'rejected', 'conflict'} else 1,
    )
    if field_key:
        for item in req_items:
            if item.get('field_key') == field_key and item['id'] not in used:
                return item
    title = _norm_title(entry.get('title') or '')
    if not title:
        return None
    group = entry.get('group') or ''
    candidates = []
    for item in req_items:
        if item['id'] in used:
            continue
        candidate = item.get('title') or ''
        if _group_conflict(candidate, group):
            continue
        cleaned = _norm_title(candidate)
        if len(cleaned) >= 2 and (cleaned == title or cleaned in title or title in cleaned):
            candidates.append(item)
    if len(candidates) == 1:
        return candidates[0]
    return None


def _table_scoring_row(
    entry: dict,
    index: int,
    ctx: dict,
    *,
    matched: dict | None,
    field_key: str,
    multi_group: bool,
) -> dict:
    """Scoring row built from a parsed scoring table (primary source when present)."""
    source = entry.get('source') or {}
    row_identity = f'scoring:{field_key}'
    display_title = scoring_requirements.scoring_display_title(entry, multi_group) or '评分项'
    source_refs = [{
        'block_id': source.get('block_id'),
        'page': source.get('page'),
        'section_path': source.get('section_path') or [],
        'source': 'parsed_table',
    }]
    original_max_score = entry.get('max_score')
    max_score = original_max_score
    score_text = format_score(max_score)
    original_score_text = score_text
    score_source = 'parsed_table'
    human_adjusted = False
    human_confirmed_value = None
    if matched:
        row = ctx['row_by_req'].get(matched['id'])
        section = _resolve_section(matched, row, ctx)
        requirement_item_id = matched['id']
        review_status = matched.get('review_status') or 'draft'
        if review_status == 'confirmed':
            human_confirmed_value = (matched.get('normalized_value') or '').strip()
            human_score = _score_from_value(human_confirmed_value)
            score_source = 'human_confirmed'
            if human_score is not None:
                max_score = human_score
                score_text = format_score(human_score)
                human_adjusted = (
                    original_max_score is None
                    or abs(float(human_score) - float(original_max_score)) > 1e-9
                )
            elif not original_score_text and human_confirmed_value:
                score_text = human_confirmed_value
    else:
        row = None
        section = _resolve_section(
            {'title': display_title, 'field_key': field_key}, None, ctx,
        )
        requirement_item_id = row_identity
        review_status = 'conflict' if entry.get('identity_conflict') else 'draft'
    probe_item = {'title': display_title, 'raw_text': entry.get('criteria_raw') or ''}
    return _build_scoring_row(
        ctx,
        requirement_item_id=requirement_item_id,
        title=display_title,
        max_score=max_score,
        score_text=score_text,
        criteria_raw=entry.get('criteria_raw') or '',
        tiers=entry.get('tiers') or [],
        proofs=entry.get('proof_requirements') or [],
        review_status=review_status,
        source_refs=source_refs,
        probe_item=probe_item,
        row=row,
        section=section,
        extra={
            'id': row_identity,
            'field_key': field_key,
            'source': 'parsed_table',
            'dimension': entry.get('dimension') or '',
            'group': entry.get('group') or '',
            'matched_requirement_item_id': matched['id'] if matched else None,
            'page': source.get('page'),
            'original_max_score': original_max_score,
            'original_score_text': original_score_text,
            'score_source': score_source,
            'human_adjusted': human_adjusted,
            'human_confirmed_value': human_confirmed_value,
        },
    )


def _table_scoring_rows(ctx: dict, *, include_rejected: bool = False) -> list[dict]:
    entries = scoring_items_from_blocks(ctx.get('parsed_blocks') or [])
    if not entries:
        return []
    multi_group = len({entry.get('group') for entry in entries if entry.get('group')}) > 1
    used: set[str] = set()
    resolved = []
    for index, entry in enumerate(entries):
        field_key = scoring_requirements.scoring_field_key(entry)
        matched = _match_table_requirement(entry, ctx, field_key=field_key, used=used)
        if matched:
            used.add(matched['id'])
        resolved.append((entry, index, matched, field_key))
    rows = [
        _table_scoring_row(
            entry, index, ctx, matched=matched, field_key=field_key, multi_group=multi_group,
        )
        for entry, index, matched, field_key in resolved
    ]
    if include_rejected:
        return rows
    return [row for row in rows if row.get('review_status') != 'rejected']


def _expected_total_from_blocks(blocks: list[dict]) -> float | None:
    pattern = re.compile(r'综合评分\s*(?:满分|总分)[^\d\n]{0,6}(\d+(?:\.\d+)?)\s*分')
    for block in blocks or []:
        match = pattern.search(block.get('text') or '')
        if match:
            return float(match.group(1))
    return None


def _scoring_summary_extras(
    rows: list[dict],
    req_scoring: list[dict],
    ctx: dict,
    *,
    pending_matched_ids: set[str] | None = None,
) -> dict:
    groups: dict[str, dict] = {}
    for row in rows:
        if row.get('source') != 'parsed_table':
            continue
        group = row.get('group') or ''
        bucket = groups.setdefault(group, {
            'group': group, 'item_count': 0, 'total_score': 0.0, 'items_without_score': 0,
        })
        bucket['item_count'] += 1
        if row.get('max_score') is not None:
            bucket['total_score'] = round(bucket['total_score'] + float(row['max_score']), 2)
        else:
            bucket['items_without_score'] += 1
    group_totals = list(groups.values())
    expected_total = _expected_total_from_blocks(ctx.get('parsed_blocks') or [])
    warnings: list[dict] = []
    if expected_total is not None:
        for bucket in group_totals:
            total = bucket['total_score']
            if total + 0.01 < expected_total:
                missing = round(expected_total - total, 2)
                warnings.append({
                    'code': 'group_total_incomplete',
                    'group': bucket['group'],
                    'expected_total': expected_total,
                    'actual_total': total,
                    'missing_score': missing,
                    'message': (
                        f'评分表分组「{bucket["group"] or "默认"}」识别总分 {total:g} 分，'
                        f'低于文件综合评分满分 {expected_total:g} 分，可能遗漏评分项（缺 {missing:g} 分）'
                    ),
                })
    matched_ids = {
        row.get('matched_requirement_item_id')
        for row in rows
        if row.get('source') == 'parsed_table' and row.get('matched_requirement_item_id')
    }
    matched_ids.update(pending_matched_ids or set())
    unmatched = [
        {
            'id': item['id'],
            'title': item.get('title'),
            'normalized_value': item.get('normalized_value'),
            'raw_text': (item.get('raw_text') or '')[:800],
            'field_key': item.get('field_key'),
            'review_status': item.get('review_status') or 'draft',
            'review_note': item.get('review_note') or '',
            'source_refs': item.get('source_refs') or [],
        }
        for item in req_scoring
        if item['id'] not in matched_ids
    ]
    pending_review = [
        entry for entry in unmatched
        if entry.get('review_status') == 'conflict'
    ]
    if pending_review:
        titles = '、'.join(str(entry.get('title') or '未命名') for entry in pending_review[:5])
        warnings.append({
            'code': 'legacy_scoring_pending_review',
            'count': len(pending_review),
            'items': [entry.get('title') for entry in pending_review],
            'message': (
                f'要求清单中有 {len(pending_review)} 个旧评分候选未能与评分表自动对齐，'
                f'已保留并标记为待人工核对（{titles}），请确认或驳回'
            ),
        })
    return {
        'group_totals': group_totals,
        'expected_total': expected_total,
        'warnings': warnings,
        'unmatched_requirement_scoring': unmatched,
    }


def _rejected_scoring_items(ctx: dict) -> list[dict]:
    return [
        {
            'id': item['id'],
            'requirement_item_id': item['id'],
            'title': item.get('title'),
            'normalized_value': item.get('normalized_value'),
            'raw_text': (item.get('raw_text') or '')[:1200],
            'field_key': item.get('field_key'),
            'review_status': 'rejected',
            'source_refs': item.get('source_refs') or [],
        }
        for item in ctx['items']
        if item.get('category') == 'scoring' and item.get('review_status') == 'rejected'
    ]


def scoring_analysis(bid_version_id: str, user: Principal) -> dict:
    ctx = _load_context(bid_version_id, user)
    req_scoring = [
        item for item in ctx['items']
        if item.get('category') == 'scoring' and item.get('review_status') != 'rejected'
    ]
    all_table_rows = _table_scoring_rows(ctx, include_rejected=True)
    table_rows = [row for row in all_table_rows if row.get('review_status') != 'rejected']
    if all_table_rows:
        rows = table_rows
        source = 'parsed_table'
    else:
        rows = [_scoring_row(item, ctx) for item in req_scoring]
        source = 'requirements'
    pending_rows = [row for row in rows if row.get('review_status') == 'conflict']
    active_rows = [row for row in rows if row.get('review_status') != 'conflict']
    rows = active_rows
    known_scores = [row['max_score'] for row in rows if row['max_score'] is not None]
    total_score = round(sum(known_scores), 2) if known_scores else 0
    pending_scores = [
        row['max_score'] for row in pending_rows if row['max_score'] is not None
    ]
    pending_total_score = round(sum(pending_scores), 2) if pending_scores else 0
    estimated_total_score = round(total_score + pending_total_score, 2)
    by_gap: dict[str, int] = {}
    for row in rows:
        by_gap[row['gap_status']] = by_gap.get(row['gap_status'], 0) + 1
    extras = _scoring_summary_extras(
        rows,
        req_scoring,
        ctx,
        pending_matched_ids={
            row.get('matched_requirement_item_id')
            for row in pending_rows
            if row.get('matched_requirement_item_id')
        },
    )
    if pending_rows:
        pending_titles = '、'.join(
            str(row.get('title') or '未命名') for row in pending_rows[:5]
        )
        extras['warnings'].append({
            'code': 'scoring_identity_conflict_pending_review',
            'count': len(pending_rows),
            'items': [row.get('title') for row in pending_rows],
            'pending_total_score': pending_total_score,
            'message': (
                f'有 {len(pending_rows)} 个评分项身份存在歧义（{pending_titles}），'
                '已从目录／响应矩阵／成章排除，请人工确认或驳回后再生成'
            ),
        })
    rejected_items = _rejected_scoring_items(ctx)
    return {
        'bid_version_id': bid_version_id,
        'project_id': ctx['project_id'],
        'document_version_id': ctx['document_version_id'],
        'summary': {
            'source': source,
            'total_items': len(rows),
            'total_score': total_score,
            'estimated_total_score': estimated_total_score,
            'confirmed_total_score': round(sum(
                row['max_score'] for row in rows
                if row.get('review_status') == 'confirmed' and row['max_score'] is not None
            ), 2),
            'pending_review_items': len(pending_rows),
            'pending_review_total_score': pending_total_score,
            'items_with_score': len(known_scores),
            'covered_sections': sum(1 for row in rows if row['section_id']),
            'drafted_sections': sum(1 for row in rows if row['section_has_body']),
            'by_gap_status': by_gap,
            'open_items': sum(1 for row in rows if row['gap_status'] not in {'drafted'}),
            'requirement_scoring_items': len(req_scoring),
            'table_scoring_items': len(rows),
            'rejected_items': len(rejected_items),
            'group_count': len({row.get('group') for row in rows if row.get('group')}),
            'expected_total': extras['expected_total'],
            'groups': extras['group_totals'],
            'warnings': extras['warnings'],
            'unmatched_requirement_scoring': len(extras['unmatched_requirement_scoring']),
        },
        'items': rows,
        'pending_review_scoring': pending_rows,
        'unmatched_requirement_scoring': extras['unmatched_requirement_scoring'],
        'rejected_requirement_scoring': rejected_items,
    }


def _risk_row(item: dict, ctx: dict) -> dict:
    row = ctx['row_by_req'].get(item['id'])
    section = _resolve_section(item, row, ctx)
    section_has_body = bool(section and _substantive_body(section.get('body_markdown') or ''))
    matches, expired = _match_assets(item, ctx)
    metadata_only = _metadata_only_matches(item, ctx) if not matches else []
    response_status = (row or {}).get('response_status') or ('mapped' if section else 'uncovered')
    required = _required_materials_for_risk(item)
    if response_status in {'responded', 'waived'}:
        status = 'responded'
    elif response_status == 'missing_material':
        status = 'missing'
    elif expired and not matches:
        status = 'expired_material'
    elif matches:
        status = 'matched'
    elif metadata_only:
        # Assets exist by title/tag but have no uploaded file: never show green.
        status = 'missing'
    else:
        status = 'pending'
    missing: list[str] = []
    if status == 'missing' and metadata_only and not matches and response_status not in {'missing_material'}:
        missing = [
            f'关联资产“{a.get("title") or "未命名"}”未上传附件，仅有元数据不能作为证明'
            for a in metadata_only[:3]
        ]
    elif status == 'missing':
        missing = list((row or {}).get('missing_materials') or required)
    elif status == 'expired_material':
        missing = ['关联资产已过期：' + '、'.join(a.get('title') or '' for a in expired[:3])]
    elif status == 'pending':
        missing = required
    return {
        'requirement_item_id': item['id'],
        'category': item.get('category'),
        'title': (item.get('title') or '条款').strip(),
        'raw_text': (item.get('raw_text') or item.get('normalized_value') or '')[:1200],
        'review_status': item.get('review_status') or 'draft',
        'source_refs': item.get('source_refs') or [],
        'required_materials': required,
        'matched_assets': [_asset_brief(a) for a in matches],
        'metadata_only_assets': [_asset_brief(a) for a in metadata_only],
        'expired_assets': [_asset_brief(a) for a in expired],
        'section_id': (section or {}).get('id'),
        'section_title': (section or {}).get('title'),
        'section_has_body': section_has_body,
        'response_id': (row or {}).get('id'),
        'response_status': response_status,
        'status': status,
        'status_label': {
            'matched': '已匹配', 'responded': '已处理', 'expired_material': '材料过期',
            'missing': '缺材料', 'pending': '待核对',
        }.get(status, status),
        'missing_materials': missing,
        'action': _RISK_ACTION.get(status, ''),
    }


def risk_checklist(bid_version_id: str, user: Principal) -> dict:
    ctx = _load_context(bid_version_id, user)
    items = [
        item for item in ctx['items']
        if item.get('category') in {'qualification', 'rejection'}
        and item.get('review_status') != 'rejected'
    ]
    rows = [_risk_row(item, ctx) for item in items]
    rows.sort(key=lambda row: (0 if row['category'] == 'qualification' else 1, row['status'] != 'pending'))
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for row in rows:
        by_category[row['category']] = by_category.get(row['category'], 0) + 1
        by_status[row['status']] = by_status.get(row['status'], 0) + 1
    return {
        'bid_version_id': bid_version_id,
        'project_id': ctx['project_id'],
        'document_version_id': ctx['document_version_id'],
        'summary': {
            'total': len(rows),
            'by_category': by_category,
            'by_status': by_status,
            'open_items': sum(1 for row in rows if row['status'] in {'missing', 'expired_material', 'pending'}),
            'matched_items': by_status.get('matched', 0),
        },
        'items': rows,
    }


def _generic_gap_row(item: dict, ctx: dict) -> dict | None:
    """Gap row for commercial / technical requirements (outside scoring & risk)."""
    row = ctx['row_by_req'].get(item['id'])
    if not row:
        return None
    status = row.get('response_status') or 'uncovered'
    missing = list(row.get('missing_materials') or [])
    if status == 'responded' or status == 'drafted' or status == 'waived':
        return None
    if status not in {'uncovered', 'mapped', 'missing_material'} and not missing:
        return None
    section = _resolve_section(item, row, ctx)
    return {
        'requirement_item_id': item['id'],
        'category': item.get('category'),
        'title': (item.get('title') or '要求').strip(),
        'priority': 'medium' if not row.get('is_mandatory') else 'high',
        'status': 'missing_material' if status == 'missing_material' else ('section_empty' if status == 'mapped' else 'unlinked'),
        'section_title': (section or {}).get('title'),
        'reasons': missing or (['章节正文待补充'] if status == 'mapped' else ['尚未映射响应章节']),
        'missing_materials': missing,
        'asset_matches': [],
        'review_status': item.get('review_status') or 'draft',
        'source_refs': item.get('source_refs') or [],
    }


def material_gaps(bid_version_id: str, user: Principal) -> dict:
    ctx = _load_context(bid_version_id, user)
    gaps: list[dict] = []
    seen: set[str] = set()

    def _push(entry: dict) -> None:
        key = entry.get('id') or entry['requirement_item_id']
        if key in seen:
            return
        seen.add(key)
        gaps.append(entry)

    items = [item for item in ctx['items'] if item.get('review_status') != 'rejected']
    table_scoring = _table_scoring_rows(ctx)
    for row in table_scoring:
        if row['gap_status'] == 'drafted':
            continue
        _push({
            'id': row.get('id'),
            'field_key': row.get('field_key'),
            'group': row.get('group'),
            'requirement_item_id': row['requirement_item_id'],
            'category': 'scoring',
            'title': row['title'],
            'priority': 'medium',
            'status': row['gap_status'],
            'section_title': row['section_title'],
            'reasons': row['missing_materials'] or [row['todo']],
            'missing_materials': row['missing_materials'],
            'asset_matches': row['asset_matches'],
            'review_status': row['review_status'],
            'source_refs': row['source_refs'],
            'todo': row['todo'],
        })
    for item in items:
        category = item.get('category')
        if category == 'scoring':
            if table_scoring:
                continue
            row = _scoring_row(item, ctx)
            if row['gap_status'] == 'drafted':
                continue
            _push({
                'id': row.get('id'),
                'field_key': row.get('field_key'),
                'requirement_item_id': row['requirement_item_id'],
                'category': 'scoring',
                'title': row['title'],
                'priority': 'medium',
                'status': row['gap_status'],
                'section_title': row['section_title'],
                'reasons': row['missing_materials'] or [row['todo']],
                'missing_materials': row['missing_materials'],
                'asset_matches': row['asset_matches'],
                'review_status': row['review_status'],
                'source_refs': row['source_refs'],
                'todo': row['todo'],
            })
        elif category in {'qualification', 'rejection'}:
            row = _risk_row(item, ctx)
            if row['status'] in {'matched', 'responded'}:
                continue
            _push({
                'requirement_item_id': row['requirement_item_id'],
                'category': category,
                'title': row['title'],
                'priority': 'high',
                'status': row['status'],
                'section_title': row['section_title'],
                'reasons': row['missing_materials'] or row['required_materials'],
                'missing_materials': row['missing_materials'],
                'asset_matches': row['matched_assets'],
                'review_status': row['review_status'],
                'source_refs': row['source_refs'],
                'todo': row['action'],
            })
        elif category in {'commercial', 'technical'}:
            row = _generic_gap_row(item, ctx)
            if row:
                _push(row)

    gaps.sort(key=lambda entry: (
        _GAP_PRIORITY.get(entry['priority'], 9),
        {'qualification': 0, 'rejection': 1, 'scoring': 2, 'commercial': 3, 'technical': 4}.get(entry['category'], 9),
    ))
    by_priority: dict[str, int] = {}
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    for entry in gaps:
        by_priority[entry['priority']] = by_priority.get(entry['priority'], 0) + 1
        by_category[entry['category']] = by_category.get(entry['category'], 0) + 1
        by_status[entry['status']] = by_status.get(entry['status'], 0) + 1

    asset_gaps = [
        {
            'asset_id': asset.get('id'),
            'title': asset.get('title'),
            'category': asset.get('category'),
            'expires_on': asset.get('expires_on'),
            'status': asset.get('status'),
            'reasons': ['关联资产已过期或不可用，不能默认用于生成'],
        }
        for asset in ctx['expired_assets']
    ]
    scoring_extras = _scoring_summary_extras(
        table_scoring,
        [
            item for item in items
            if item.get('category') == 'scoring'
        ],
        ctx,
    )
    return {
        'bid_version_id': bid_version_id,
        'project_id': ctx['project_id'],
        'document_version_id': ctx['document_version_id'],
        'summary': {
            'total': len(gaps),
            'by_priority': by_priority,
            'by_category': by_category,
            'by_status': by_status,
            'asset_gap_count': len(asset_gaps),
        },
        'warnings': scoring_extras['warnings'],
        'group_totals': scoring_extras['group_totals'],
        'gaps': gaps,
        'asset_gaps': asset_gaps,
    }
