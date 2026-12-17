"""Read-only bid analysis views: scoring plan, qualification/rejection risk list, material gaps.

All three views are derived from persisted requirements, outline sections, the
response matrix and linked enterprise assets; no new tables are introduced.
"""
from __future__ import annotations

import re

from bid_agent.core.identity import Principal
from bid_agent.repositories import assets, bids, jobs, requirements as requirement_repo, responses
from bid_agent.services import enterprise_assets
from bid_agent.services.response_matrix import _substantive_body
from bid_agent.services.score_coverage import _extract_score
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
    if not version_id:
        return []
    try:
        job = jobs.latest_version_job(version_id, user, kind='parse')
        if not job or job.get('status') != 'succeeded':
            return []
        parsed = jobs.get_result(job['id'], user)
        return list(parsed.get('blocks') or [])
    except Exception:  # noqa: BLE001 - analysis views degrade to requirements-only
        return []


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
    matrix_rows = responses.list_for_bid(bid_version_id, user)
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
        'score_mapping': (bid.get('score_coverage') or {}).get('mapping') or {},
    }


def _resolve_section(item: dict, row: dict | None, ctx: dict) -> dict | None:
    if row and row.get('section_id'):
        section = ctx['section_by_id'].get(row['section_id'])
        if section:
            return section
    key = ctx['score_mapping'].get(item.get('title') or '')
    if key and key in {s.get('section_key') for s in ctx['sections']}:
        return next(s for s in ctx['sections'] if s.get('section_key') == key)
    title = (item.get('title') or '').strip()
    if title:
        for section in ctx['sections']:
            if title in (section.get('title') or ''):
                return section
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
    usable = enterprise_assets.match_assets_for_requirement(item, ctx['usable_assets'])
    if usable:
        return usable, []
    expired_candidates = [{**asset, 'usable': True} for asset in ctx['expired_assets']]
    expired = enterprise_assets.match_assets_for_requirement(item, expired_candidates)
    return [], expired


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


def _scoring_row(item: dict, ctx: dict) -> dict:
    row = ctx['row_by_req'].get(item['id'])
    section = _resolve_section(item, row, ctx)
    raw_text = item.get('raw_text') or item.get('normalized_value') or ''
    max_score = (
        _extract_score(item.get('normalized_value') or '')
        or _extract_score(item.get('raw_text') or '')
        or _extract_score(item.get('title') or '')
    )
    return _build_scoring_row(
        ctx,
        requirement_item_id=item['id'],
        title=(item.get('title') or '评分项').strip(),
        max_score=max_score,
        score_text=item.get('normalized_value') or (f'{max_score:g}分' if max_score is not None else ''),
        criteria_raw=raw_text,
        tiers=parse_tiers(raw_text, max_score),
        proofs=extract_proof_requirements(_item_text(item)),
        review_status=item.get('review_status') or 'draft',
        source_refs=item.get('source_refs') or [],
        probe_item=item,
        row=row,
        section=section,
        extra={'source': 'requirement'},
    )


def _match_table_requirement(entry: dict, ctx: dict) -> dict | None:
    title = re.sub(r'\s+', '', entry.get('title') or '')
    if not title:
        return None
    for item in ctx['items']:
        if item.get('category') != 'scoring' or item.get('review_status') == 'rejected':
            continue
        candidate = re.sub(r'\s+', '', item.get('title') or '')
        if candidate and len(candidate) >= 2 and (candidate == title or candidate in title or title in candidate):
            return item
    return None


def _table_scoring_row(entry: dict, index: int, ctx: dict) -> dict:
    """Scoring row built from a parsed scoring table (primary source when present)."""
    matched = _match_table_requirement(entry, ctx)
    source = entry.get('source') or {}
    source_refs = [{
        'block_id': source.get('block_id'),
        'page': source.get('page'),
        'section_path': source.get('section_path') or [],
        'source': 'parsed_table',
    }]
    if matched:
        row = ctx['row_by_req'].get(matched['id'])
        section = _resolve_section(matched, row, ctx)
        requirement_item_id = matched['id']
        review_status = matched.get('review_status') or 'draft'
    else:
        row = None
        section = _resolve_section({'title': entry.get('title') or ''}, None, ctx)
        requirement_item_id = f"table:{source.get('block_id') or 'block'}:{index}"
        review_status = 'draft'
    max_score = entry.get('max_score')
    probe_item = {'title': entry.get('title') or '', 'raw_text': entry.get('criteria_raw') or ''}
    return _build_scoring_row(
        ctx,
        requirement_item_id=requirement_item_id,
        title=entry.get('title') or '评分项',
        max_score=max_score,
        score_text=f'{max_score:g}分' if max_score is not None else '',
        criteria_raw=entry.get('criteria_raw') or '',
        tiers=entry.get('tiers') or [],
        proofs=entry.get('proof_requirements') or [],
        review_status=review_status,
        source_refs=source_refs,
        probe_item=probe_item,
        row=row,
        section=section,
        extra={
            'source': 'parsed_table',
            'dimension': entry.get('dimension') or '',
            'group': entry.get('group') or '',
            'matched_requirement_item_id': matched['id'] if matched else None,
            'page': source.get('page'),
        },
    )


def _table_scoring_rows(ctx: dict) -> list[dict]:
    entries = scoring_items_from_blocks(ctx.get('parsed_blocks') or [])
    return [_table_scoring_row(entry, index, ctx) for index, entry in enumerate(entries)]


def scoring_analysis(bid_version_id: str, user: Principal) -> dict:
    ctx = _load_context(bid_version_id, user)
    req_scoring = [
        item for item in ctx['items']
        if item.get('category') == 'scoring' and item.get('review_status') != 'rejected'
    ]
    table_rows = _table_scoring_rows(ctx)
    if table_rows:
        rows = table_rows
        source = 'parsed_table'
    else:
        rows = [_scoring_row(item, ctx) for item in req_scoring]
        source = 'requirements'
    known_scores = [row['max_score'] for row in rows if row['max_score'] is not None]
    total_score = round(sum(known_scores), 2) if known_scores else 0
    by_gap: dict[str, int] = {}
    for row in rows:
        by_gap[row['gap_status']] = by_gap.get(row['gap_status'], 0) + 1
    return {
        'bid_version_id': bid_version_id,
        'project_id': ctx['project_id'],
        'document_version_id': ctx['document_version_id'],
        'summary': {
            'source': source,
            'total_items': len(rows),
            'total_score': total_score,
            'items_with_score': len(known_scores),
            'covered_sections': sum(1 for row in rows if row['section_id']),
            'drafted_sections': sum(1 for row in rows if row['section_has_body']),
            'by_gap_status': by_gap,
            'open_items': sum(1 for row in rows if row['gap_status'] not in {'drafted'}),
            'requirement_scoring_items': len(req_scoring),
            'table_scoring_items': len(table_rows),
            'group_count': len({row.get('group') for row in rows if row.get('group')}),
        },
        'items': rows,
    }


def _risk_row(item: dict, ctx: dict) -> dict:
    row = ctx['row_by_req'].get(item['id'])
    section = _resolve_section(item, row, ctx)
    section_has_body = bool(section and _substantive_body(section.get('body_markdown') or ''))
    matches, expired = _match_assets(item, ctx)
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
    else:
        status = 'pending'
    missing: list[str] = []
    if status == 'missing':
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
        if entry['requirement_item_id'] in seen:
            return
        seen.add(entry['requirement_item_id'])
        gaps.append(entry)

    items = [item for item in ctx['items'] if item.get('review_status') != 'rejected']
    table_scoring = _table_scoring_rows(ctx)
    for row in table_scoring:
        if row['gap_status'] == 'drafted':
            continue
        _push({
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
        'gaps': gaps,
        'asset_gaps': asset_gaps,
    }