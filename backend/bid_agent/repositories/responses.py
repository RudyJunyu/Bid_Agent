"""Requirement response matrix rows linked to bid versions."""
from __future__ import annotations

import json
import re
from typing import Any

from bid_agent.core.body_validity import (
    formal_body_problem,
    has_substantive_content,
)
from bid_agent.core.identity import Principal
from bid_agent.core.package_scope import (
    SCOPE_GENERAL,
    SCOPE_UNKNOWN,
    requirement_scope,
    section_conflicts_scope,
    section_scope_info,
    section_scope_pending,
)
from bid_agent.core.waivers import (
    collect_invalid_waivers,
    is_source_mandatory,
    item_view_from_row,
    validate_waiver,
    waiver_error_message,
)
from bid_agent.repositories import assets as asset_repo, reviews
from bid_agent.repositories.platform import ConflictError, NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access

RESPONSE_STATUSES = (
    'uncovered',
    'mapped',
    'drafted',
    'responded',
    'waived',
    'missing_material',
)
DEVIATION_STATUSES = ('pending_review', 'no_deviation', 'positive', 'negative')
PRESERVED_STATUSES = {'responded', 'waived', 'missing_material'}
_AUTO_SUMMARY_PREFIXES = ('可用资产：',)


def _is_auto_missing_material(value: str) -> bool:
    from bid_agent.core.material_gaps import is_auto_missing_material

    return is_auto_missing_material(value)


def _is_auto_summary(value: str) -> bool:
    text = str(value or '').strip()
    return not text or any(text.startswith(prefix) for prefix in _AUTO_SUMMARY_PREFIXES)


def _scope_label(info: dict) -> str:
    packages = ','.join(info.get('packages') or [])
    if packages:
        return packages
    if info.get('scope') == SCOPE_GENERAL:
        return '通用'
    if info.get('scope') == SCOPE_UNKNOWN:
        return '范围待确认'
    return ''


def _section_scope_label(info: dict) -> str:
    packages = ','.join(info.get('packages') or [])
    if packages:
        return packages
    if info.get('scope') == SCOPE_GENERAL:
        return '通用章节'
    return '未识别作用域'


def _section_group_conflict(record: dict) -> tuple[str, str, bool]:
    info = requirement_scope(record, prefix='requirement_')
    requirement_group = _scope_label(info)
    section_info = section_scope_info(record.get('section_title'))
    section_group = _section_scope_label(section_info)
    conflict = section_conflicts_scope(info, section_info)
    return (requirement_group, section_group, conflict)


def _parse_manual_fields(raw) -> set[str] | None:
    if raw is None:
        return None
    try:
        values = json.loads(raw or '[]')
    except (TypeError, ValueError):
        return set()
    if not isinstance(values, list):
        return set()
    return {str(value) for value in values if value}


def _detect_legacy_manual_fields(previous: dict, item: dict) -> set[str]:
    """Conservative provenance guess for rows created before explicit tracking."""
    fields: set[str] = set()
    if (previous.get('response_status') or '') in PRESERVED_STATUSES:
        fields.add('response_status')
    if str(previous.get('notes') or '').strip():
        fields.add('notes')
    if not _is_auto_summary(str(previous.get('response_summary') or '')):
        fields.add('response_summary')
    try:
        materials = json.loads(previous.get('missing_materials_json') or '[]')
    except (TypeError, ValueError):
        materials = []
    if any(not _is_auto_missing_material(material) for material in materials):
        fields.add('missing_materials')
    if bool(previous.get('is_mandatory')) != bool(item.get('is_mandatory')):
        fields.add('is_mandatory')
    if (
        str(previous.get('deviation_status') or 'pending_review') != 'pending_review'
        or str(previous.get('deviation_description') or '').strip()
        or previous.get('deviation_confirmed_by')
    ):
        fields.update({'deviation_status', 'deviation_description'})
    return fields


def _section_body_has_content(body: Any) -> bool:
    """One definition of “section has body” for matrix lists and single GET."""
    return has_substantive_content(body)


def _apply_body_validity(item: dict, body: Any) -> dict:
    item['section_has_body'] = _section_body_has_content(body)
    if item.get('section_id'):
        requirement_text = '\n'.join(dict.fromkeys(
            str(value).strip()
            for value in (item.get('requirement_value'), item.get('requirement_raw_text'))
            if value and str(value).strip()
        )) or None
        item['formal_body_problem'] = formal_body_problem(
            body,
            requirement_id=item.get('requirement_item_id'),
            requirement_title=item.get('requirement_title'),
            requirement_text=requirement_text,
            category=item.get('requirement_category'),
            clause_required=True,
        )
    elif str(item.get('response_status') or '') == 'responded':
        item['formal_body_problem'] = 'missing_section'
    else:
        item['formal_body_problem'] = None
    return item


def public_row(row) -> dict:
    item = dict(row)
    item['requirement_source_refs'] = json.loads(item.pop('requirement_source_refs_json', None) or '[]')
    item['is_mandatory'] = bool(item.get('is_mandatory')) or is_source_mandatory(item_view_from_row(item))
    item['missing_materials'] = json.loads(item.pop('missing_materials_json') or '[]')
    raw_manual = item.pop('manual_fields_json', None)
    item['manual_fields'] = (
        None if raw_manual is None else sorted(_parse_manual_fields(raw_manual) or set())
    )
    item['deviation_status'] = item.get('deviation_status') or 'pending_review'
    item['deviation_description'] = item.get('deviation_description') or ''
    return item


def _decorate_section_link(item: dict) -> dict:
    manual = item.get('manual_fields')
    if manual is not None and 'section_id' in manual:
        source = 'manual'
    elif manual is not None:
        source = 'auto'
    elif item.get('section_id'):
        source = 'legacy'
    else:
        source = None
    scope_info = requirement_scope(item, prefix='requirement_')
    section_info = section_scope_info(item.get('section_title'))
    requirement_group, section_group, conflict = _section_group_conflict(item)
    pending_scope = bool(scope_info.get('pending'))
    scope_pending = bool(item.get('section_title')) and section_scope_pending(scope_info, section_info)
    if conflict:
        warning = (
            f'章节「{item.get("section_title") or ""}」属于{section_group}，'
            f'与要求包组{requirement_group}不一致'
        )
        if source == 'manual':
            warning += '，已保留人工指定章节，请核对'
        else:
            warning += '，请核对章节映射'
    elif pending_scope:
        warning = '条款包号范围未确定，已保留待人工确认，请核对章节映射'
    elif scope_pending:
        warning = (
            f'章节「{item.get("section_title") or ""}」未识别出包号作用域，'
            '不能自动视为公共章节，请人工确认适用范围'
        )
    else:
        warning = ''
    item['section_link_source'] = source
    item['section_group_conflict'] = conflict
    item['section_link_pending_scope'] = pending_scope
    item['section_link_scope_pending'] = scope_pending
    item['requirement_scope'] = scope_info.get('scope')
    item['requirement_scope_packages'] = list(scope_info.get('packages') or [])
    item['section_scope'] = section_info.get('scope')
    item['section_scope_packages'] = list(section_info.get('packages') or [])
    item['section_link_warning'] = warning
    return item


def replace_matrix(
    *,
    project_id: str,
    bid_version_id: str,
    user: Principal,
    rows: list[dict],
) -> list[dict]:
    """Persist the rebuilt matrix.

    Section links are resolved by the service (``section_link_source`` tells
    whether a link is ``auto``, ``manual`` or an untouched ``legacy`` link) and
    stored as-is here. Human-edited fields are tracked explicitly through
    ``manual_fields_json``; rows upgraded from older schemas fall back to the
    legacy text-prefix heuristics once and are then tracked explicitly.
    """
    timestamp = now()
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        bid = conn.execute(
            'SELECT id,project_id FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid or bid['project_id'] != project_id:
            raise NotFoundError('标书版本不存在或不属于当前项目')

        existing = {
            row['requirement_item_id']: dict(row)
            for row in conn.execute(
                'SELECT * FROM requirement_responses WHERE bid_version_id=?',
                (bid_version_id,),
            ).fetchall()
        }
        keep_ids: set[str] = set()
        matrix_changed = False
        changed_fields: set[str] = set()
        for item in rows:
            req_id = item['requirement_item_id']
            previous = existing.get(req_id)
            previous_missing = (
                json.loads(previous['missing_materials_json'] or '[]') if previous else []
            )
            if previous is None:
                manual_fields: set[str] = set()
            else:
                parsed_manual = _parse_manual_fields(previous.get('manual_fields_json'))
                if parsed_manual is None:
                    manual_fields = _detect_legacy_manual_fields(previous, item)
                else:
                    manual_fields = set(parsed_manual)
            if previous is not None and item.get('section_link_source') == 'legacy':
                # The matrix service kept an untouched historical link because
                # no scope-compatible automatic target exists (for example a
                # package clause in an untagged legacy chapter).  Protect that
                # preserved link explicitly on later rebuilds; older rows stored
                # ``manual_fields_json='[]'`` and previously stayed ``auto``
                # forever, which made evidence generation reject them.
                manual_fields.add('section_id')

            if previous is not None and 'response_status' in manual_fields:
                response_status = previous['response_status']
            else:
                response_status = item.get('response_status') or 'uncovered'
            if response_status not in RESPONSE_STATUSES:
                raise ValueError(f'非法响应状态：{response_status}')

            if previous is not None and 'response_summary' in manual_fields:
                response_summary = previous['response_summary']
            else:
                response_summary = item.get('response_summary') or ''

            generated_missing = list(item.get('missing_materials') or [])
            if previous is not None and 'missing_materials' in manual_fields:
                custom_missing = [
                    material for material in previous_missing
                    if not _is_auto_missing_material(material)
                ]
            else:
                custom_missing = []
            missing_materials = list(dict.fromkeys([*generated_missing, *custom_missing]))

            if previous is not None and 'notes' in manual_fields:
                notes = previous['notes']
            else:
                notes = item.get('notes') or ''

            if previous is not None and (
                'deviation_status' in manual_fields or 'deviation_description' in manual_fields
            ):
                deviation_status = previous.get('deviation_status') or 'pending_review'
                if deviation_status not in DEVIATION_STATUSES:
                    deviation_status = 'pending_review'
                deviation_description = previous.get('deviation_description') or ''
                deviation_edited_by = previous.get('deviation_edited_by')
                deviation_edited_at = previous.get('deviation_edited_at')
                deviation_confirmed_by = previous.get('deviation_confirmed_by')
                deviation_confirmed_at = previous.get('deviation_confirmed_at')
            else:
                deviation_status = 'pending_review'
                deviation_description = ''
                deviation_edited_by = None
                deviation_edited_at = None
                deviation_confirmed_by = None
                deviation_confirmed_at = None

            if previous is not None and 'is_mandatory' in manual_fields:
                is_mandatory = bool(item.get('is_mandatory') or previous.get('is_mandatory'))
            else:
                is_mandatory = bool(item.get('is_mandatory'))

            section_id = item.get('section_id')
            if section_id:
                section = conn.execute(
                    'SELECT id FROM bid_sections WHERE id=? AND bid_version_id=?',
                    (section_id, bid_version_id),
                ).fetchone()
                if not section:
                    raise ValueError('章节不属于当前标书版本')

            row_id = (previous or {}).get('id') or new_id('rr')
            created_by = (previous or {}).get('created_by') or user.id
            created_at = (previous or {}).get('created_at') or timestamp
            manual_fields_json = json.dumps(sorted(manual_fields), ensure_ascii=False)
            next_state = {
                'section_id': section_id,
                'response_status': response_status,
                'is_mandatory': is_mandatory,
                'response_summary': response_summary,
                'missing_materials_json': json.dumps(missing_materials, ensure_ascii=False),
                'notes': notes,
                'deviation_status': deviation_status,
                'deviation_description': deviation_description,
            }
            row_updated_at = timestamp
            if previous is None:
                matrix_changed = True
                changed_fields.add('row_added')
            else:
                diff = _changed_response_fields(previous, next_state)
                if diff or manual_fields_json != (previous.get('manual_fields_json') or '[]'):
                    row_updated_at = timestamp
                else:
                    # Pure rebuild without content changes keeps optimistic-lock
                    # version token (updated_at) stable so concurrent editor
                    # drafts do not get false 409 conflicts; updated_by still
                    # records the rebuild operator.
                    row_updated_at = previous.get('updated_at') or timestamp
                if diff:
                    matrix_changed = True
                    changed_fields.update(diff)

            conn.execute(
                '''INSERT INTO requirement_responses(
                    id,project_id,bid_version_id,requirement_item_id,section_id,
                    response_status,is_mandatory,response_summary,missing_materials_json,
                    notes,deviation_status,deviation_description,
                    deviation_edited_by,deviation_edited_at,
                    deviation_confirmed_by,deviation_confirmed_at,
                    manual_fields_json,created_by,created_at,updated_by,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(bid_version_id, requirement_item_id) DO UPDATE SET
                     section_id=excluded.section_id,
                     response_status=excluded.response_status,
                     is_mandatory=excluded.is_mandatory,
                     response_summary=excluded.response_summary,
                     missing_materials_json=excluded.missing_materials_json,
                     notes=excluded.notes,
                     deviation_status=excluded.deviation_status,
                     deviation_description=excluded.deviation_description,
                     deviation_edited_by=excluded.deviation_edited_by,
                     deviation_edited_at=excluded.deviation_edited_at,
                     deviation_confirmed_by=excluded.deviation_confirmed_by,
                     deviation_confirmed_at=excluded.deviation_confirmed_at,
                     manual_fields_json=excluded.manual_fields_json,
                     updated_by=excluded.updated_by,
                     updated_at=excluded.updated_at''',
                (
                    row_id,
                    project_id,
                    bid_version_id,
                    req_id,
                    section_id,
                    response_status,
                    1 if is_mandatory else 0,
                    response_summary,
                    json.dumps(missing_materials, ensure_ascii=False),
                    notes,
                    deviation_status,
                    deviation_description,
                    deviation_edited_by,
                    deviation_edited_at,
                    deviation_confirmed_by,
                    deviation_confirmed_at,
                    manual_fields_json,
                    created_by,
                    created_at,
                    user.id,
                    row_updated_at,
                ),
            )
            keep_ids.add(req_id)

        stale = [req_id for req_id in existing if req_id not in keep_ids]
        for req_id in stale:
            previous = existing.get(req_id) or {}
            if _has_manual_response(previous):
                # Keep historical human edits even if the parent requirement is
                # no longer part of the rebuilt matrix.
                continue
            conn.execute(
                '''DELETE FROM requirement_responses
                   WHERE bid_version_id=? AND requirement_item_id=?''',
                (bid_version_id, req_id),
            )
            matrix_changed = True
            changed_fields.add('row_removed')
        if matrix_changed:
            _revoke_matrix_approval(
                conn,
                project_id=project_id,
                bid_version_id=bid_version_id,
                actor=user,
                changed_fields=sorted(changed_fields),
            )
    return list_for_bid(bid_version_id, user)


def _material_list(raw) -> list[str]:
    try:
        values = json.loads(raw or '[]') if isinstance(raw, str) else (raw or [])
    except (TypeError, ValueError):
        values = []
    if not isinstance(values, list):
        return []
    return [str(value) for value in values]


def _response_signature(row: dict) -> tuple:
    """Export/review-relevant content of one response row."""
    return (
        row.get('section_id') or None,
        row.get('response_status') or 'uncovered',
        bool(row.get('is_mandatory')),
        str(row.get('response_summary') or ''),
        tuple(_material_list(row.get('missing_materials_json'))),
        str(row.get('notes') or ''),
        row.get('deviation_status') or 'pending_review',
        str(row.get('deviation_description') or ''),
    )


def _changed_response_fields(before: dict, after: dict) -> list[str]:
    labels = (
        ('section_id', 'section_id'),
        ('response_status', 'response_status'),
        ('is_mandatory', 'is_mandatory'),
        ('response_summary', 'response_summary'),
        ('missing_materials_json', 'missing_materials'),
        ('notes', 'notes'),
        ('deviation_status', 'deviation_status'),
        ('deviation_description', 'deviation_description'),
    )
    old = _response_signature(before)
    new = _response_signature(after)
    return [label for (_, label), left, right in zip(labels, old, new) if left != right]


def _revoke_matrix_approval(
    conn,
    *,
    project_id: str,
    bid_version_id: str,
    actor: Principal,
    changed_fields: list[str] | None = None,
) -> None:
    """Matrix content changed: drop approval and reopen the check gate in-transaction."""
    reviews.revoke_approved_runs_for_bid(
        conn,
        project_id=project_id,
        bid_version_id=bid_version_id,
        actor=actor,
        section_id=None,
        reason=reviews.MATRIX_CHANGE_NOTE,
        change='matrix',
        detail={'changed_fields': sorted(changed_fields or [])},
    )
    reviews.reopen_check_stage(
        conn,
        project_id=project_id,
        actor=actor,
        notes=reviews.MATRIX_CHANGE_NOTE,
        reason_code='matrix_changed',
    )


def _has_manual_response(row: dict) -> bool:
    parsed_manual = _parse_manual_fields(row.get('manual_fields_json'))
    if parsed_manual is not None:
        return bool(parsed_manual)
    # Legacy rows (pre-v13) fall back to text-prefix heuristics.
    if (row.get('response_status') or '') in PRESERVED_STATUSES:
        return True
    if str(row.get('notes') or '').strip():
        return True
    if not _is_auto_summary(str(row.get('response_summary') or '')):
        return True
    try:
        materials = json.loads(row.get('missing_materials_json') or '[]')
    except (TypeError, ValueError):
        materials = []
    if any(not _is_auto_missing_material(material) for material in materials):
        return True
    return False


def _decorate_clause_trace(item: dict) -> dict:
    """Expose clause provenance (marker/package/line/offset) on matrix rows."""
    refs = item.get('requirement_source_refs') or []
    ref = next(
        (
            entry for entry in refs
            if isinstance(entry, dict)
            and (
                entry.get('marker')
                or entry.get('line') is not None
                or entry.get('offset') is not None
                or entry.get('package')
            )
        ),
        refs[0] if refs and isinstance(refs[0], dict) else {},
    )
    item['requirement_marker'] = ref.get('marker')
    item['requirement_package'] = ref.get('package')
    item['requirement_package_candidates'] = list(ref.get('package_candidates') or [])
    item['requirement_source_line'] = ref.get('line')
    item['requirement_source_offset'] = ref.get('offset')
    return item


def _shape_matrix_rows(rows) -> list[dict]:
    result = []
    for row in rows:
        item = public_row(row)
        body = item.pop('section_body_markdown', None)
        _apply_body_validity(item, body)
        result.append(_decorate_clause_trace(_decorate_section_link(item)))
    return result


MATRIX_ROW_SELECT = '''SELECT rr.*,
          ri.category AS requirement_category,
          ri.title AS requirement_title,
          ri.raw_text AS requirement_raw_text,
          ri.normalized_value AS requirement_value,
          ri.review_status AS requirement_review_status,
          ri.review_note AS requirement_review_note,
          ri.field_key AS requirement_field_key,
          ri.source_refs_json AS requirement_source_refs_json,
          bs.section_key AS section_key,
          bs.title AS section_title,
          bs.body_markdown AS section_body_markdown
   FROM requirement_responses rr
   JOIN requirement_items ri ON ri.id=rr.requirement_item_id
   LEFT JOIN bid_sections bs ON bs.id=rr.section_id'''


def _list_for_bid_conn(
    conn,
    bid_version_id: str,
    user: Principal,
    *,
    include_orphans: bool = True,
) -> list[dict]:
    from bid_agent.repositories import requirements as requirement_repo

    bid = conn.execute(
        'SELECT project_id, document_version_id FROM bid_versions WHERE id=?',
        (bid_version_id,),
    ).fetchone()
    if not bid:
        raise NotFoundError('标书版本不存在')
    check_access(conn, bid['project_id'], user)
    rows = conn.execute(
        f'''{MATRIX_ROW_SELECT}
            WHERE rr.bid_version_id=?
            ORDER BY rr.is_mandatory DESC, ri.category, ri.created_at''',
        (bid_version_id,),
    ).fetchall()
    if not include_orphans:
        # Opt-in active-only view (callers generating fresh auto content).
        # Default list_for_bid keeps historical/rejected manual rows traceable;
        # consumers exclude non-active rows via is_active_for_generation.
        document_version_id = bid['document_version_id']
        active_ids: set[str] = set()
        if document_version_id:
            latest_extractor = requirement_repo.latest_extractor_version(
                document_version_id, user, conn=conn,
            )
            ext_sql = 'AND extractor_version=?' if latest_extractor is not None else ''
            params: list = [document_version_id]
            if latest_extractor is not None:
                params.append(latest_extractor)
            from bid_agent.services.score_coverage import is_structured_scoring_item

            candidate_rows = conn.execute(
                f'''SELECT id, category, field_key, normalized_value, title
                    FROM requirement_items
                    WHERE document_version_id=?
                      AND category IN ('qualification','rejection','commercial','technical','scoring')
                      AND COALESCE(review_status,'draft') <> 'rejected'
                      AND NOT (category='scoring' AND review_status='conflict')
                      {ext_sql}''',
                tuple(params),
            ).fetchall()
            active_ids = {
                row['id'] for row in candidate_rows
                if row['category'] != 'scoring' or is_structured_scoring_item(dict(row))
            }
        rows = [row for row in rows if row['requirement_item_id'] in active_ids]
    shaped = _shape_matrix_rows(rows)
    _attach_authoritative_material_gaps(shaped, bid['project_id'], user, conn=conn)
    return shaped


def _attach_authoritative_material_gaps(items: list[dict], project_id: str, user: Principal, *, conn=None) -> None:
    """Attach live material gaps and explicit proof obligations from linked assets.

    Every reader (matrix UI, review run, approval/check gate, export snapshot)
    goes through this so cleared ``missing_materials_json`` cannot hide missing
    proof files, and ``is_mandatory`` toggles cannot hide explicit proof specs.
    Never reads uncommitted nested transactions.
    """
    if not items:
        return
    from bid_agent.infrastructure.db_connection import table_exists
    from bid_agent.services.material_readiness import assess_row_materials

    linked_assets = asset_repo.list_for_project(
        project_id, user, usable_only=False, conn=conn,
    )
    approved_rejections: set[str] = set()
    if table_exists(conn, 'requirement_rejection_requests'):
        approved_rejections = {
            row['id']
            for row in conn.execute(
                "SELECT ri.id AS id FROM requirement_items ri "
                "JOIN requirement_rejection_requests rrr ON rrr.id=ri.rejection_request_id "
                "WHERE ri.project_id=? AND ri.review_status='rejected' AND rrr.status='approved'",
                (project_id,),
            ).fetchall()
        }
    for item in items:
        assessed = assess_row_materials(item, linked_assets)
        gaps = assessed['gaps']
        item['authoritative_material_gaps'] = gaps
        item['unmatched_proof_materials'] = assessed['unmatched_proof_materials']
        item['material_obligation_kind'] = assessed['material_obligation_kind']
        item['requirement_rejection_approved'] = (
            item.get('requirement_item_id') in approved_rejections
        )
        item['missing_materials'] = list(dict.fromkeys([
            *(item.get('missing_materials') or []), *gaps,
        ]))


def list_for_bid(
    bid_version_id: str,
    user: Principal,
    *,
    conn=None,
    include_orphans: bool = True,
) -> list[dict]:
    if conn is not None:
        return _list_for_bid_conn(
            conn, bid_version_id, user, include_orphans=include_orphans,
        )
    with transaction() as owned_conn:
        return _list_for_bid_conn(
            owned_conn, bid_version_id, user, include_orphans=include_orphans,
        )


def invalid_waiver_rows_for_project(
    project_id: str,
    *,
    bid_version_id: str | None = None,
    conn=None,
) -> list[dict]:
    """Waived rows of the target (default latest) bid that fail waiver rules."""
    def _run(active_conn) -> list[dict]:
        if bid_version_id:
            bid = active_conn.execute(
                'SELECT id FROM bid_versions WHERE id=? AND project_id=?',
                (bid_version_id, project_id),
            ).fetchone()
        else:
            bid = active_conn.execute(
                'SELECT id FROM bid_versions WHERE project_id=? '
                'ORDER BY created_at DESC, id DESC LIMIT 1',
                (project_id,),
            ).fetchone()
        if not bid:
            return []
        bid_id = bid['id']
        rows = active_conn.execute(
            f'''{MATRIX_ROW_SELECT}
                WHERE rr.bid_version_id=? AND rr.response_status='waived'
                ORDER BY rr.is_mandatory DESC, ri.category, ri.created_at''',
            (bid_id,),
        ).fetchall()
        shaped = _shape_matrix_rows(rows)
        return [
            {
                'id': entry['id'],
                'title': entry['title'],
                'reasons': entry['reasons'],
                'bid_version_id': bid_id,
            }
            for entry in collect_invalid_waivers(shaped)
        ]

    if conn is not None:
        return _run(conn)
    with transaction() as owned_conn:
        return _run(owned_conn)


def normalize_section_title(value: str | None) -> str:
    return re.sub(r'\s+', '', str(value or ''))


def row_matches_section(
    row: dict,
    *,
    section_id: str,
    section_key: str | None = None,
    title: str = '',
    title_ambiguous: bool = True,
) -> bool:
    """Explicit section-link matching priority.

    1. A row carrying ``section_id`` matches only that exact id (never a
       similarly titled sibling section).
    2. A row without an id may match a unique ``section_key``.
    3. Only rows missing both may fall back to an exact (not containment)
       title match, and only when the title is unambiguous.
    """
    row_section_id = row.get('section_id') or None
    if row_section_id:
        return row_section_id == section_id
    row_section_key = row.get('section_key') or None
    if row_section_key:
        return bool(section_key) and row_section_key == section_key
    row_title = normalize_section_title(row.get('section_title'))
    target_title = normalize_section_title(title)
    if not row_title or not target_title or title_ambiguous:
        return False
    return row_title == target_title


def _title_is_ambiguous(conn, bid_version_id: str, title: str) -> bool:
    normalized = normalize_section_title(title)
    if not normalized:
        return True
    rows = conn.execute(
        'SELECT title FROM bid_sections WHERE bid_version_id=?',
        (bid_version_id,),
    ).fetchall()
    matches = [
        row for row in rows
        if normalize_section_title(row['title']) == normalized
    ]
    return len(matches) != 1


def list_for_section(
    bid_version_id: str,
    user: Principal,
    *,
    section_id: str,
    section_key: str | None = None,
    title: str = '',
) -> list[dict]:
    """Matrix rows explicitly linked to one section.

    Identity priority is exact ``section_id`` → unique ``section_key`` →
    unambiguous exact title fallback (legacy rows only). Title containment is
    never used, so ``技术方案`` cannot pull rows bound to ``售后技术方案``.
    """
    with transaction() as conn:
        bid = conn.execute(
            'SELECT project_id FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid:
            raise NotFoundError('标书版本不存在')
        check_access(conn, bid['project_id'], user)
        target_title = title
        if not target_title:
            target = conn.execute(
                'SELECT title FROM bid_sections WHERE id=? AND bid_version_id=?',
                (section_id, bid_version_id),
            ).fetchone()
            target_title = target['title'] if target else ''
        title_ambiguous = _title_is_ambiguous(conn, bid_version_id, target_title)
        rows = conn.execute(
            f'''{MATRIX_ROW_SELECT}
                WHERE rr.bid_version_id=? AND (rr.section_id=? OR rr.section_id IS NULL)
                ORDER BY rr.is_mandatory DESC, ri.category, ri.created_at''',
            (bid_version_id, section_id),
        ).fetchall()
        shaped = _shape_matrix_rows(rows)
        return [
            row for row in shaped
            if row_matches_section(
                row,
                section_id=section_id,
                section_key=section_key,
                title=target_title,
                title_ambiguous=title_ambiguous,
            )
        ]


def section_ids_for_requirements(
    bid_version_id: str,
    user: Principal,
    requirement_ids: list[str],
) -> dict[str, str | None]:
    """Requirement id → human-confirmed (manual) section link inside one bid."""
    if not requirement_ids:
        return {}
    with transaction() as conn:
        bid = conn.execute(
            'SELECT project_id FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid:
            raise NotFoundError('标书版本不存在')
        check_access(conn, bid['project_id'], user)
        marks = ','.join('?' for _ in requirement_ids)
        rows = conn.execute(
            f'''SELECT requirement_item_id, section_id, manual_fields_json
                FROM requirement_responses
                WHERE bid_version_id=? AND requirement_item_id IN ({marks})
                  AND section_id IS NOT NULL''',
            (bid_version_id, *requirement_ids),
        ).fetchall()
        manual: dict[str, str] = {}
        for row in rows:
            parsed = _parse_manual_fields(row['manual_fields_json'])
            if parsed is not None and 'section_id' in parsed and row['section_id']:
                manual[row['requirement_item_id']] = row['section_id']
        return manual


def list_response_snapshots(
    bid_version_id: str,
    user: Principal,
    *,
    section_id: str | None = None,
) -> list[dict]:
    """Lightweight linked-response snapshots, optionally scoped to one section."""
    with transaction() as conn:
        bid = conn.execute(
            'SELECT project_id FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid:
            raise NotFoundError('标书版本不存在')
        check_access(conn, bid['project_id'], user)
        clauses = ['bid_version_id=?', 'section_id IS NOT NULL']
        params: list[object] = [bid_version_id]
        if section_id is not None:
            clauses.append('section_id=?')
            params.append(section_id)
        rows = conn.execute(
            f'''SELECT id,section_id,response_status,updated_at
                FROM requirement_responses
                WHERE {' AND '.join(clauses)}
                ORDER BY section_id,id''',
            params,
        ).fetchall()
        return [dict(row) for row in rows]


def get_response(response_id: str, user: Principal) -> dict:
    with transaction() as conn:
        row = conn.execute(
            '''SELECT rr.*,
                      ri.category AS requirement_category,
                      ri.title AS requirement_title,
                      ri.raw_text AS requirement_raw_text,
                      ri.normalized_value AS requirement_value,
                      ri.review_status AS requirement_review_status,
                      ri.review_note AS requirement_review_note,
                      ri.field_key AS requirement_field_key,
                      ri.source_refs_json AS requirement_source_refs_json,
                      bs.section_key AS section_key,
                      bs.title AS section_title,
                      bs.body_markdown AS section_body_markdown
               FROM requirement_responses rr
               JOIN requirement_items ri ON ri.id=rr.requirement_item_id
               LEFT JOIN bid_sections bs ON bs.id=rr.section_id
               WHERE rr.id=?''',
            (response_id,),
        ).fetchone()
        if not row:
            raise NotFoundError('响应矩阵条目不存在')
        check_access(conn, row['project_id'], user)
        item = public_row(row)
        body = item.pop('section_body_markdown', None)
        _apply_body_validity(item, body)
        _attach_authoritative_material_gaps(
            [item], item['project_id'], user, conn=conn,
        )
        return _decorate_clause_trace(_decorate_section_link(item))


def update_response(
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
    derived_status: str | None = None,
    derived_missing_materials: list[str] | None = None,
    expected_updated_at: str | None = None,
    confirm_deviation: bool = False,
) -> dict:
    timestamp = now()
    edit_requested = (
        any(value is not None for value in (
            response_status, section_id, response_summary, missing_materials, notes,
            deviation_status, deviation_description, is_mandatory,
            derived_status, derived_missing_materials,
        ))
        or bool(clear_section)
    )
    if confirm_deviation and edit_requested:
        raise ValueError('偏离审批确认必须单独提交，不能同时修改其他字段')
    with transaction(immediate=True) as conn:
        row = conn.execute(
            '''SELECT rr.*, ri.field_key AS requirement_field_key,
                      ri.title AS requirement_title, bs.title AS section_title,
                      ri.category AS requirement_category,
                      ri.raw_text AS requirement_raw_text,
                      ri.normalized_value AS requirement_value,
                      ri.review_status AS requirement_review_status,
                      ri.review_note AS requirement_review_note,
                      ri.source_refs_json AS requirement_source_refs_json
               FROM requirement_responses rr
               JOIN requirement_items ri ON ri.id=rr.requirement_item_id
               LEFT JOIN bid_sections bs ON bs.id=rr.section_id
               WHERE rr.id=?''',
            (response_id,),
        ).fetchone()
        if not row:
            raise NotFoundError('响应矩阵条目不存在')
        row = dict(row)
        check_access(conn, row['project_id'], user, write=True)
        if (
            expected_updated_at is not None
            and str(row['updated_at'] or '') != str(expected_updated_at)
        ):
            # Optimistic lock: another tab/user changed this row since it was read.
            raise ConflictError('响应行已被其他人更新，请刷新矩阵后重试')

        parsed_manual = _parse_manual_fields(row['manual_fields_json'])
        if parsed_manual is None:
            manual_fields = _detect_legacy_manual_fields(row, row)
            # Legacy rebuilds always preserved is_mandatory.
            manual_fields.add('is_mandatory')
            if row['section_id']:
                _, _, conflict = _section_group_conflict(row)
                if not conflict:
                    manual_fields.add('section_id')
        else:
            manual_fields = parsed_manual
        status_changed = response_status is not None and response_status != row['response_status']
        if status_changed:
            manual_fields.add('response_status')
        if section_id is not None or clear_section:
            manual_fields.add('section_id')
        if response_summary is not None:
            manual_fields.add('response_summary')
        if missing_materials is not None:
            manual_fields.add('missing_materials')
        if notes is not None:
            manual_fields.add('notes')
        if is_mandatory is not None:
            manual_fields.add('is_mandatory')
        if deviation_status is not None:
            if deviation_status not in DEVIATION_STATUSES:
                raise ValueError(f'非法偏离状态：{deviation_status}')
            manual_fields.add('deviation_status')
        if deviation_description is not None:
            manual_fields.add('deviation_description')

        if status_changed:
            status = response_status
        elif derived_status is not None:
            status = derived_status
        else:
            status = row['response_status']
        if status not in RESPONSE_STATUSES:
            raise ValueError(f'非法响应状态：{status}')

        next_section = row['section_id']
        if clear_section:
            next_section = None
        elif section_id is not None:
            section = conn.execute(
                'SELECT id, body_markdown FROM bid_sections WHERE id=? AND bid_version_id=?',
                (section_id, row['bid_version_id']),
            ).fetchone()
            if not section:
                raise ValueError('章节不属于当前标书版本')
            next_section = section_id
        section_touched = clear_section or section_id is not None

        next_section_body = None
        if next_section:
            body_row = conn.execute(
                'SELECT body_markdown FROM bid_sections WHERE id=?', (next_section,),
            ).fetchone()
            next_section_body = body_row['body_markdown'] if body_row else None
        if (
            status == 'responded'
            and not confirm_deviation
            and (status_changed or section_touched)
        ):
            if not next_section:
                raise ValueError('正式响应需要关联包含实质性正文的响应章节，请先完善章节正文')
            problem = formal_body_problem(
                next_section_body,
                requirement_id=row['requirement_item_id'],
                requirement_title=row.get('requirement_title'),
                requirement_text='\n'.join(filter(None, [
                    str(row.get('requirement_value') or '').strip(),
                    str(row.get('requirement_raw_text') or '').strip(),
                ])),
                category=row.get('requirement_category'),
                clause_required=True,
            )
            if problem:
                from bid_agent.core.body_validity import formal_body_problem_label
                raise ValueError(
                    '正式响应校验未通过：' + formal_body_problem_label(problem)
                    + '；请先完善本章正文（不能使用占位正文），再标记为已响应'
                )

        from bid_agent.services.material_readiness import authoritative_row_material_gaps

        live_row_view = {**row, 'missing_materials': []}
        live_material_gaps = authoritative_row_material_gaps(
            live_row_view,
            asset_repo.list_for_project(row['project_id'], user, usable_only=False, conn=conn),
        )
        previous_materials: list = []
        try:
            previous_materials = json.loads(row['missing_materials_json'] or '[]')
        except (TypeError, ValueError):
            previous_materials = []
        source_for_custom = missing_materials if missing_materials is not None else previous_materials
        custom_missing = [
            material for material in (source_for_custom or [])
            if material and not _is_auto_missing_material(material)
        ]
        if derived_missing_materials is not None:
            section_flags = [
                entry for entry in derived_missing_materials
                if entry in ('待映射响应章节', '章节正文待补充')
            ]
        else:
            # Recompute section reminders from the post-update state; never
            # resurrect stale '待映射响应章节' from before section_id was set.
            section_flags = []
            if status == 'uncovered' or not next_section:
                if status in {'uncovered', 'mapped'}:
                    section_flags.append('待映射响应章节')
            elif status == 'mapped' and not has_substantive_content(next_section_body or ''):
                section_flags.append('章节正文待补充')
        # Persist live material gaps into missing_materials_json on every write so
        # client PATCH missing_materials=[] or SQL-auditing tools cannot observe
        # an artificially cleared material-gap column.
        merged_materials = list(dict.fromkeys([
            *section_flags, *live_material_gaps, *custom_missing,
        ]))
        materials = json.dumps(merged_materials, ensure_ascii=False)

        next_summary = row['response_summary'] if response_summary is None else response_summary
        next_notes = row['notes'] if notes is None else notes
        row['requirement_source_refs'] = json.loads(row.get('requirement_source_refs_json') or '[]')
        source_item = item_view_from_row(row)
        source_required = is_source_mandatory(source_item)
        if source_required and is_mandatory is False:
            raise ValueError('原始要求为强制条款，不能通过响应矩阵取消强制属性')
        next_mandatory = int(source_required or bool(
            row['is_mandatory'] if is_mandatory is None else is_mandatory
        ))
        previous_deviation_status = row.get('deviation_status') or 'pending_review'
        previous_deviation_description = row.get('deviation_description') or ''
        next_deviation_status = (
            previous_deviation_status if deviation_status is None else deviation_status
        )
        if next_deviation_status not in DEVIATION_STATUSES:
            raise ValueError(f'非法偏离状态：{next_deviation_status}')
        next_deviation_description = (
            previous_deviation_description
            if deviation_description is None
            else str(deviation_description).strip()
        )
        deviation_changed = (
            next_deviation_status != previous_deviation_status
            or next_deviation_description != previous_deviation_description
        )
        if deviation_changed:
            # 编辑偏离结论或说明只算重新提交，不等于审批通过；确认必须由另一人单独提交。
            next_deviation_edited_by = user.id
            next_deviation_edited_at = timestamp
            next_deviation_confirmed_by = None
            next_deviation_confirmed_at = None
        else:
            next_deviation_edited_by = row.get('deviation_edited_by')
            next_deviation_edited_at = row.get('deviation_edited_at')
            next_deviation_confirmed_by = row.get('deviation_confirmed_by')
            next_deviation_confirmed_at = row.get('deviation_confirmed_at')
        if confirm_deviation:
            if previous_deviation_status == 'pending_review':
                raise ValueError('偏离状态仍为待审，不能确认偏离审批')
            last_editor = str(
                row.get('deviation_edited_by') or row.get('updated_by') or ''
            ).strip()
            if not last_editor:
                raise ValueError('缺少偏离编辑人记录，无法确认偏离审批')
            if last_editor == user.id:
                raise ValueError('偏离审批人不能与最后修改人相同（偏离编辑人），请由另一名有权限人员确认')
            next_deviation_confirmed_by = user.id
            next_deviation_confirmed_at = timestamp
        next_updated_by = row['updated_by'] if confirm_deviation else user.id
        changed_fields = _changed_response_fields(
            row,
            {
                'section_id': next_section,
                'response_status': status,
                'is_mandatory': bool(next_mandatory),
                'response_summary': next_summary,
                'missing_materials_json': materials,
                'notes': next_notes,
                'deviation_status': next_deviation_status,
                'deviation_description': next_deviation_description,
            },
        )
        if confirm_deviation or (
            (row.get('deviation_confirmed_by') or row.get('deviation_confirmed_at'))
            and not (next_deviation_confirmed_by and next_deviation_confirmed_at)
        ):
            changed_fields.append('deviation_confirmed_by')
        row_updated_at = timestamp if changed_fields else (row['updated_at'] or timestamp)
        waiver_touched = bool(
            status_changed
            or response_summary is not None
            or notes is not None
            or deviation_status is not None
            or deviation_description is not None
            or confirm_deviation
        )
        if status == 'waived' and waiver_touched:
            prospective = {
                **row,
                'response_status': status,
                'response_summary': next_summary,
                'notes': next_notes,
                'missing_materials_json': materials,
                'deviation_status': next_deviation_status,
                'deviation_description': next_deviation_description,
                'deviation_edited_by': next_deviation_edited_by,
                'deviation_edited_at': next_deviation_edited_at,
                'deviation_confirmed_by': next_deviation_confirmed_by,
                'deviation_confirmed_at': next_deviation_confirmed_at,
                'manual_fields_json': json.dumps(sorted(manual_fields), ensure_ascii=False),
                'updated_by': next_updated_by,
                'updated_at': timestamp,
            }
            waiver_valid, waiver_reasons = validate_waiver(source_item, prospective)
            if not waiver_valid:
                raise ValueError(waiver_error_message(waiver_reasons))
        conn.execute(
            '''UPDATE requirement_responses SET
                 response_status=?,
                 section_id=?,
                 response_summary=?,
                 missing_materials_json=?,
                 notes=?,
                 deviation_status=?,
                 deviation_description=?,
                 deviation_edited_by=?,
                 deviation_edited_at=?,
                 deviation_confirmed_by=?,
                 deviation_confirmed_at=?,
                 is_mandatory=?,
                 manual_fields_json=?,
                 updated_by=?,
                 updated_at=?
               WHERE id=?''',
            (
                status,
                next_section,
                next_summary,
                materials,
                next_notes,
                next_deviation_status,
                next_deviation_description,
                next_deviation_edited_by,
                next_deviation_edited_at,
                next_deviation_confirmed_by,
                next_deviation_confirmed_at,
                next_mandatory,
                json.dumps(sorted(manual_fields), ensure_ascii=False),
                next_updated_by,
                row_updated_at,
                response_id,
            ),
        )
        if changed_fields:
            _revoke_matrix_approval(
                conn,
                project_id=row['project_id'],
                bid_version_id=row['bid_version_id'],
                actor=user,
                changed_fields=changed_fields,
            )
    return get_response(response_id, user)