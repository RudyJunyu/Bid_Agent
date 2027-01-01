"""Shared waiver validation rules.

A ``waived`` response only counts when the clause is waivable, the waiver has a
written business basis, a human operation record, an operator/time pair and an
approved deviation record.  The same rules must gate:

- response-matrix writes (reject invalid waivers at write time);
- compliance checks (flag invalid waivers instead of skipping them);
- stage gates / formal export (block invalid waiver rows);
- offline quality metrics (count only valid waivers).

Reason codes are stable and reused verbatim by the offline evaluator.
"""
from __future__ import annotations

import json
from typing import Any

from bid_agent.core.body_validity import formal_body_problem_label

WAIVER_REASON_LABELS: dict[str, str] = {
    'not_waived': '状态不是已豁免',
    'non_waivable_mandatory_clause': '★实质性/资格/否决类条款不可豁免',
    'missing_waiver_reason': '缺少书面豁免理由',
    'missing_operation_record': '缺少人工修改记录（response_status 未记入 manual_fields）',
    'missing_operator': '缺少操作人',
    'missing_operation_time': '缺少操作时间',
    'missing_approval_status': '偏离审批状态未通过（豁免仅适用于已确认的偏离，不可为无偏离 no_deviation）',
    'missing_approval_record': '缺少审批人/审批时间记录',
    'approval_separate_from_editor': '偏离审批人不能与最后修改人相同',
    'missing_approval_basis': '缺少审批依据说明',
}


def row_manual_fields(row: dict[str, Any]) -> set[str]:
    value = row.get('manual_fields')
    if isinstance(value, (list, tuple, set)):
        return {str(item) for item in value if str(item).strip()}
    raw = row.get('manual_fields_json')
    if isinstance(raw, list):
        return {str(item) for item in raw if str(item).strip()}
    if not isinstance(raw, str) or not raw.strip():
        return set()
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return set()
    if not isinstance(parsed, list):
        return set()
    return {str(item) for item in parsed if str(item).strip()}


def item_marker(item: dict[str, Any]) -> str:
    refs = item.get('source_refs')
    if isinstance(refs, list):
        for ref in refs:
            if isinstance(ref, dict) and ref.get('marker'):
                return str(ref['marker'])
    title = str(item.get('title') or '')
    for marker in ('★', '▲'):
        if marker in title:
            return marker
    for field in ('normalized_value', 'raw_text'):
        lead = str(item.get(field) or '').lstrip()
        for marker in ('★', '▲'):
            if lead.startswith(marker):
                return marker
    return ''


def item_view_from_row(row: dict[str, Any]) -> dict[str, Any]:
    """Build the requirement-item view used by waiver rules from a matrix row."""
    return {
        'id': row.get('requirement_item_id') or row.get('id'),
        'category': row.get('requirement_category') or row.get('category'),
        'title': row.get('requirement_title') or row.get('title'),
        'normalized_value': row.get('requirement_value') or row.get('normalized_value'),
        'raw_text': row.get('requirement_raw_text') or row.get('raw_text'),
        'field_key': row.get('requirement_field_key') or row.get('field_key'),
        'source_refs': row.get('requirement_source_refs') or row.get('source_refs') or [],
        'review_note': row.get('requirement_review_note') or row.get('review_note') or '',
        'rejection_approved': bool(
            row.get('requirement_rejection_approved') or row.get('rejection_approved')
        ),
    }


def requires_independent_rejection(item: dict[str, Any]) -> bool:
    """Items that cannot be rejected in one step by a single editor.

    Covers qualification/rejection, ★/▲, non-waivable substantive clauses,
    clauses with affirmative proof-material demands, and explicit mandatory
    modal wording.  Scoring items keep their lightweight reasoned rejection.
    """
    category = str(item.get('category') or '')
    if category == 'scoring':
        return False
    if category in {'qualification', 'rejection'}:
        return True
    if is_star_requirement(item) or item_marker(item) in {'★', '▲'}:
        return True
    if is_non_waivable_clause(item):
        return True
    from bid_agent.core.material_obligations import has_explicit_proof_obligation

    if has_explicit_proof_obligation(item):
        return True
    text = f'{item.get("title") or ""} {item.get("normalized_value") or ""} {item.get("raw_text") or ""}'
    return any(token in text for token in ('必须', '应当', '须提供', '不得', '严禁'))


def is_rejection_exempt(item: dict[str, Any], row: dict[str, Any] | None = None) -> bool:
    """Whether ``review_status='rejected'`` may legitimately exempt an item in gates.

    Fail-closed: protected items require a persisted approved rejection request
    (annotated ``rejection_approved=True`` by the repository); ordinary non-
    protected rejections require a recorded non-empty reason.  Unapproved legacy
    or hand-written rejected flags never bypass formal gates.
    """
    row = row or {}
    status = str(
        item.get('review_status') or row.get('requirement_review_status') or ''
    )
    if status != 'rejected':
        return False
    if requires_independent_rejection(item):
        return bool(
            item.get('rejection_approved') or row.get('requirement_rejection_approved')
        )
    note = str(
        item.get('review_note') or row.get('requirement_review_note') or ''
    ).strip()
    return bool(note)


def is_source_mandatory(item: dict) -> bool:
    category = item.get('category')
    # Scoring criteria are tracked by score coverage, not mandatory closed-loop status.
    if category == 'scoring':
        return False
    if category in {'qualification', 'rejection'}:
        return True
    text = f'{item.get("title") or ""} {item.get("normalized_value") or ""} {item.get("raw_text") or ""}'
    markers = ('★', '▲', '必须', '应当', '不得', '严禁', '实质性', '废标', '否决')
    return item_marker(item) in {'★', '▲'} or any(token in text for token in markers)


def is_non_waivable_clause(item: dict[str, Any]) -> bool:
    """★实质性要求、资格/否决类条款不得以“豁免”跳过响应。"""
    category = str(item.get('category') or '')
    if category in {'qualification', 'rejection'}:
        return True
    title = str(item.get('title') or '')
    text = ' '.join(
        str(item.get(key) or '') for key in ('title', 'normalized_value', 'raw_text')
    )
    if is_star_requirement(item) or '★' in title:
        return True
    # "非实质性条款" explicitly means NON-substantive; strip negated phrasing
    # before matching bare "实质性" so normal clauses remain waivable.
    normalized_text = (
        text.replace('非实质性', '')
        .replace('不构成实质性', '')
        .replace('不属于实质性', '')
        .replace('不作实质性', '')
    )
    return any(token in normalized_text for token in ('实质性', '废标', '否决', '无效投标', '不得偏离'))


def validate_waiver(item: dict[str, Any], row: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return ``(valid, reason_codes)`` for a waived response row."""
    reasons: list[str] = []
    if str(row.get('response_status') or '') != 'waived':
        return (False, ['not_waived'])
    if is_non_waivable_clause(item):
        reasons.append('non_waivable_mandatory_clause')
    reason_text = ' '.join(
        str(row.get(key) or '')
        for key in ('response_summary', 'notes', 'deviation_description')
    )
    if len(''.join(reason_text.split())) < 6:
        reasons.append('missing_waiver_reason')
    manual = row_manual_fields(row)
    if 'response_status' not in manual:
        reasons.append('missing_operation_record')
    if not str(row.get('updated_by') or '').strip():
        reasons.append('missing_operator')
    if not str(row.get('updated_at') or '').strip():
        reasons.append('missing_operation_time')
    # Waiving a response while claiming "no deviation" is contradictory:
    # a row with no deviation must be answered normally, not waived.
    if str(row.get('deviation_status') or 'pending_review') not in {
        'positive', 'negative',
    }:
        reasons.append('missing_approval_status')
    confirmed_by = str(row.get('deviation_confirmed_by') or '').strip()
    if not (confirmed_by and str(row.get('deviation_confirmed_at') or '').strip()):
        reasons.append('missing_approval_record')
    else:
        deviation_editor = str(
            row.get('deviation_edited_by') or row.get('updated_by') or ''
        ).strip()
        if confirmed_by == deviation_editor:
            reasons.append('approval_separate_from_editor')
    if len(''.join(str(row.get('deviation_description') or '').split())) < 4:
        reasons.append('missing_approval_basis')
    return (not reasons, reasons)


def waiver_error_message(reasons: list[str]) -> str:
    labels = [WAIVER_REASON_LABELS.get(reason, reason) for reason in reasons]
    return '豁免校验未通过：' + '；'.join(labels)


def collect_invalid_waivers(rows: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """All waived matrix rows that fail the shared waiver rules.

    Returns ``[{'row': row, 'id': ..., 'title': ..., 'reasons': [...]}]`` so
    stage gates and export can block with an itemised message.
    """
    invalid: list[dict[str, Any]] = []
    for row in rows or []:
        if str(row.get('response_status') or '') != 'waived':
            continue
        valid, reasons = validate_waiver(item_view_from_row(row), row)
        if valid:
            continue
        invalid.append({
            'row': row,
            'id': row.get('requirement_item_id') or row.get('id'),
            'title': row.get('requirement_title') or row.get('title') or '未命名要求',
            'reasons': reasons,
        })
    return invalid

def require_star_responses(items: list[dict], rows: list[dict]) -> None:
    """Review decisions cannot substitute for formal responses to active ★ items."""
    by_id = {row.get('requirement_item_id'): row for row in rows}
    pending = []
    for item in items:
        if item.get('category') == 'scoring':
            continue
        if item.get('review_status') == 'rejected' and is_rejection_exempt(item):
            continue
        if not is_star_requirement(item):
            continue
        row = by_id.get(item['id'], {})
        if star_response_pending(row):
            pending.append(item.get('title') or item['id'])
    if pending:
        raise ValueError(f'{len(pending)} 条★要求未正式响应、缺少正文或材料：' + '；'.join(pending[:3]))


def star_response_pending(row: dict) -> bool:
    formal_problem = row.get('formal_body_problem')
    return (
        row.get('response_status') != 'responded' or not row.get('section_has_body')
        or bool(formal_problem)
        or bool(row.get('missing_materials') or row.get('section_group_conflict'))
    )


def require_formal_response_bodies(items: list[dict], rows: list[dict]) -> None:
    """Every ``responded`` row must point at substantive, placeholder-free prose.

    This is the shared gate for review approval, the check stage and export
    preflight: a seeded placeholder body cannot be marked as a formal response
    and then slip through by accepting findings.  Non-scoring mandatory clauses
    must have their own aligned response block, and scoring rows must have a
    substantive own response block without unresolved placeholders.

    Rows belonging to requirements absent from ``items`` are checked directly
    via their matrix ``formal_body_problem`` / ``section_has_body`` fields.
    """
    by_id = {row.get('requirement_item_id'): row for row in rows}
    item_by_id = {item.get('id'): item for item in items}
    problems: list[str] = []
    for item in items:
        if item.get('category') == 'scoring':
            continue
        if item.get('review_status') == 'rejected' and is_rejection_exempt(item):
            continue
        row = by_id.get(item['id'])
        if not row or str(row.get('response_status') or '') != 'responded':
            continue
        problem = row.get('formal_body_problem')
        if problem is None and not row.get('section_has_body'):
            problem = 'placeholder_body'
        if problem:
            title = item.get('title') or item['id']
            problems.append(f'{title}（{formal_body_problem_label(problem)}）')
    # Scoring rows also require substantive own-block bodies; ``items`` in some
    # direct callers omits scoring rows, so match via row category too.
    for row in rows or []:
        category = row.get('requirement_category') or row.get('category')
        if category != 'scoring':
            continue
        item = item_by_id.get(row.get('requirement_item_id')) or {}
        review_item = item or item_view_from_row(row)
        if is_rejection_exempt(review_item, row):
            continue
        if str(row.get('response_status') or '') != 'responded':
            continue
        problem = row.get('formal_body_problem')
        if problem is None and not row.get('section_has_body'):
            problem = 'placeholder_body'
        if problem:
            title = row.get('requirement_title') or row.get('title') or row.get('requirement_item_id')
            problems.append(f'{title}（{formal_body_problem_label(problem)}）')
    if problems:
        raise ValueError(
            f'{len(problems)} 条标记为正式响应的要求缺少实质性正文：'
            + '；'.join(problems[:3])
        )


def require_non_star_mandatory_materials(items: list[dict], rows: list[dict]) -> None:
    """Non-star, non-scoring explicit proof obligations must be satisfied.

    Only two legitimate exemptions exist for ``responded`` non-star rows:

    - a valid approved deviation waiver (``validate_waiver``) on a waivable item;
    - a legitimate ``rejected`` requirement (reason for ordinary items, or an
      independently approved rejection request for protected items).

    As documented since round 8, non-star rows not marked ``responded`` keep
    human risk-acceptance via ``/decide`` for their material findings.  Generic
    asset-matching hints (``未匹配到可用企业资产`` etc.) never enter this hard gate.
    Scoring items stay governed by score coverage risk acceptance.
    """
    from bid_agent.core.material_obligations import (
        explicit_proof_specs,
        is_hint_only_gap_label,
    )
    from bid_agent.core.material_gaps import is_material_gap_entry

    active_rows = list(rows or [])
    by_id = {
        row.get('requirement_item_id'): row
        for row in active_rows
        if row.get('requirement_item_id')
    }
    candidates: list[tuple[dict, dict | None]] = []
    seen_ids: set[Any] = set()
    for src in items or []:
        item_id = src.get('id')
        if not item_id:
            continue
        seen_ids.add(item_id)
        candidates.append((src, by_id.get(item_id)))
    for row in active_rows:
        item_id = row.get('requirement_item_id')
        if item_id not in seen_ids:
            seen_ids.add(item_id)
            candidates.append(({}, row))

    problems: list[str] = []
    for src, row in candidates:
        item = {**item_view_from_row(row or {}), **(src or {})}
        item['review_status'] = (
            (src or {}).get('review_status') or (row or {}).get('requirement_review_status')
        )
        item['review_note'] = (
            (src or {}).get('review_note') or (row or {}).get('requirement_review_note') or ''
        )
        item['rejection_approved'] = bool(
            (src or {}).get('rejection_approved')
            or (row or {}).get('requirement_rejection_approved')
        )
        if item.get('category') == 'scoring' or is_star_requirement(item):
            continue
        if is_rejection_exempt(item, row):
            continue
        status = str((row or {}).get('response_status') or '')
        if row is not None:
            if status == 'waived':
                valid, _reasons = validate_waiver(item, row)
                if valid:
                    continue
            # Round 8 documented boundary retained: non-star material gaps on
            # non-``responded`` rows may be accepted as risk via /decide with
            # human notes.  Only rows claimed as formal ``responded`` responses
            # (plus unapproved rejected rows masquerading as exempt) hard-block.
            if status not in {'responded', 'waived'}:
                continue

        if row is not None and 'unmatched_proof_materials' in row:
            display = [
                f'待补证明材料：{label}'
                for label in (row.get('unmatched_proof_materials') or [])
            ]
        elif row is None:
            # Rejected item omitted from active matrix rows without a valid
            # rejection approval: fail closed on affirmative proof specs.
            if item.get('review_status') != 'rejected':
                continue
            display = [
                f"待补证明材料：{spec['label']}"
                for spec in explicit_proof_specs(item)
            ]
        else:
            raw_gaps = (
                row.get('authoritative_material_gaps')
                if 'authoritative_material_gaps' in row
                else [m for m in (row.get('missing_materials') or []) if is_material_gap_entry(m)]
            )
            display = [
                str(gap) for gap in (raw_gaps or [])
                if is_material_gap_entry(gap) and not is_hint_only_gap_label(gap)
            ]
        if display:
            title = item.get('title') or item.get('id') or '未命名要求'
            problems.append(f"{title}（{'、'.join(str(g) for g in display[:2])}）")
    if problems:
        raise ValueError(
            f'{len(problems)} 条非★强制要求正式响应缺少证明材料，须补齐关联证明材料或经有效双人偏离审批豁免'
            '（取消强制标记、调整响应状态、未审批驳回或风险接受均不可绕过）：'
            + '；'.join(problems[:3])
        )


def is_star_requirement(item: dict) -> bool:
    return item.get('category') != 'scoring' and (
        item_marker(item) == '★'
        or str(item.get('title') or '').lstrip().startswith('★')
        or str(item.get('normalized_value') or '').lstrip().startswith('★')
        or str(item.get('raw_text') or '').lstrip().startswith('★')
    )
