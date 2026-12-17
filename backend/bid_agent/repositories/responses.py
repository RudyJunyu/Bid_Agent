"""Requirement response matrix rows linked to bid versions."""
from __future__ import annotations

import json
import re

from bid_agent.core.identity import Principal
from bid_agent.repositories.platform import NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access

RESPONSE_STATUSES = (
    'uncovered',
    'mapped',
    'drafted',
    'responded',
    'waived',
    'missing_material',
)
PRESERVED_STATUSES = {'responded', 'waived', 'missing_material'}
_AUTO_MISSING_PREFIXES = (
    '待映射响应章节',
    '章节正文待补充',
    '未匹配到可用企业资产',
    '关联资产已过期不可用：',
    '企业资质／证明材料：',
    '业绩／合同证明：',
)
_AUTO_SUMMARY_PREFIXES = ('可用资产：',)
_PACKAGE_RE = re.compile(r'第\s*([0-9一二三四五六七八九十百]+)\s*包')


def _is_auto_missing_material(value: str) -> bool:
    text = str(value or '').strip()
    return any(text == prefix or text.startswith(prefix) for prefix in _AUTO_MISSING_PREFIXES)


def _is_auto_summary(value: str) -> bool:
    text = str(value or '').strip()
    return not text or any(text.startswith(prefix) for prefix in _AUTO_SUMMARY_PREFIXES)


def _package_group(text: str | None) -> str:
    match = _PACKAGE_RE.search(str(text or ''))
    return f'第{match.group(1)}包' if match else ''


def _requirement_group(field_key: str | None, title: str | None) -> str:
    raw = str(field_key or '')
    if raw.startswith('score:'):
        parts = raw.split(':', 2)
        if len(parts) > 1:
            group = re.sub(r'\s+', '', parts[1])
            if group and group != 'default':
                return group
    return _package_group(title)


def _section_group_conflict(record: dict) -> tuple[str, str, bool]:
    requirement_group = _requirement_group(
        record.get('requirement_field_key'), record.get('requirement_title'),
    )
    section_group = _package_group(record.get('section_title'))
    return (
        requirement_group,
        section_group,
        bool(requirement_group and section_group and requirement_group != section_group),
    )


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
    return fields


def public_row(row) -> dict:
    item = dict(row)
    item['is_mandatory'] = bool(item.get('is_mandatory'))
    item['missing_materials'] = json.loads(item.pop('missing_materials_json') or '[]')
    raw_manual = item.pop('manual_fields_json', None)
    item['manual_fields'] = (
        None if raw_manual is None else sorted(_parse_manual_fields(raw_manual) or set())
    )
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
    requirement_group, section_group, conflict = _section_group_conflict(item)
    if conflict:
        warning = (
            f'章节「{item.get("section_title") or ""}」属于{section_group}，'
            f'与要求包组{requirement_group}不一致'
        )
        if source == 'manual':
            warning += '，已保留人工指定章节，请核对'
        else:
            warning += '，请核对章节映射'
    else:
        warning = ''
    item['section_link_source'] = source
    item['section_group_conflict'] = conflict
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
                    if item.get('section_link_source') == 'legacy':
                        # Keep the pre-tracking link protected on later rebuilds.
                        manual_fields.add('section_id')
                else:
                    manual_fields = parsed_manual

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

            if previous is not None and 'is_mandatory' in manual_fields:
                is_mandatory = bool(previous.get('is_mandatory'))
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

            conn.execute(
                '''INSERT INTO requirement_responses(
                    id,project_id,bid_version_id,requirement_item_id,section_id,
                    response_status,is_mandatory,response_summary,missing_materials_json,
                    notes,manual_fields_json,created_by,created_at,updated_by,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                   ON CONFLICT(bid_version_id, requirement_item_id) DO UPDATE SET
                     section_id=excluded.section_id,
                     response_status=excluded.response_status,
                     is_mandatory=excluded.is_mandatory,
                     response_summary=excluded.response_summary,
                     missing_materials_json=excluded.missing_materials_json,
                     notes=excluded.notes,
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
                    manual_fields_json,
                    created_by,
                    created_at,
                    user.id,
                    timestamp,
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
    return list_for_bid(bid_version_id, user)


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


def _shape_matrix_rows(rows) -> list[dict]:
    result = []
    for row in rows:
        item = public_row(row)
        item['requirement_source_refs'] = json.loads(
            item.pop('requirement_source_refs_json') or '[]'
        )
        body = item.pop('section_body_markdown', None)
        item['section_has_body'] = bool(str(body or '').strip())
        result.append(_decorate_section_link(item))
    return result


MATRIX_ROW_SELECT = '''SELECT rr.*,
          ri.category AS requirement_category,
          ri.title AS requirement_title,
          ri.raw_text AS requirement_raw_text,
          ri.normalized_value AS requirement_value,
          ri.review_status AS requirement_review_status,
          ri.field_key AS requirement_field_key,
          ri.source_refs_json AS requirement_source_refs_json,
          bs.section_key AS section_key,
          bs.title AS section_title,
          bs.body_markdown AS section_body_markdown
   FROM requirement_responses rr
   JOIN requirement_items ri ON ri.id=rr.requirement_item_id
   LEFT JOIN bid_sections bs ON bs.id=rr.section_id'''


def list_for_bid(bid_version_id: str, user: Principal) -> list[dict]:
    with transaction() as conn:
        bid = conn.execute(
            'SELECT project_id FROM bid_versions WHERE id=?',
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
        return _shape_matrix_rows(rows)


def list_for_section(
    bid_version_id: str,
    user: Principal,
    *,
    section_id: str,
    section_key: str | None = None,
    title: str = '',
) -> list[dict]:
    """Matrix rows linked to one section, by section id/key or contained title."""
    with transaction() as conn:
        bid = conn.execute(
            'SELECT project_id FROM bid_versions WHERE id=?',
            (bid_version_id,),
        ).fetchone()
        if not bid:
            raise NotFoundError('标书版本不存在')
        check_access(conn, bid['project_id'], user)
        conditions = ['rr.section_id=?']
        params: list[object] = [bid_version_id, section_id]
        if section_key:
            conditions.append('bs.section_key=?')
            params.append(section_key)
        if title:
            escaped = title.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            conditions.append("bs.title LIKE ? ESCAPE '\\'")
            params.append(f'%{escaped}%')
        rows = conn.execute(
            f'''{MATRIX_ROW_SELECT}
                WHERE rr.bid_version_id=? AND ({' OR '.join(conditions)})
                ORDER BY rr.is_mandatory DESC, ri.category, ri.created_at''',
            params,
        ).fetchall()
        return _shape_matrix_rows(rows)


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
        item['requirement_source_refs'] = json.loads(
            item.pop('requirement_source_refs_json') or '[]'
        )
        body = item.pop('section_body_markdown', None)
        item['section_has_body'] = bool(str(body or '').strip())
        return _decorate_section_link(item)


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
    is_mandatory: bool | None = None,
    derived_status: str | None = None,
    derived_missing_materials: list[str] | None = None,
) -> dict:
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = conn.execute(
            '''SELECT rr.*, ri.field_key AS requirement_field_key,
                      ri.title AS requirement_title, bs.title AS section_title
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
                'SELECT id FROM bid_sections WHERE id=? AND bid_version_id=?',
                (section_id, row['bid_version_id']),
            ).fetchone()
            if not section:
                raise ValueError('章节不属于当前标书版本')
            next_section = section_id

        if missing_materials is not None:
            materials = json.dumps(missing_materials, ensure_ascii=False)
        elif derived_missing_materials is not None:
            try:
                previous_materials = json.loads(row['missing_materials_json'] or '[]')
            except (TypeError, ValueError):
                previous_materials = []
            custom_missing = [
                material for material in previous_materials
                if not _is_auto_missing_material(material)
            ]
            merged = list(dict.fromkeys([*derived_missing_materials, *custom_missing]))
            materials = json.dumps(merged, ensure_ascii=False)
        else:
            materials = row['missing_materials_json']

        conn.execute(
            '''UPDATE requirement_responses SET
                 response_status=?,
                 section_id=?,
                 response_summary=?,
                 missing_materials_json=?,
                 notes=?,
                 is_mandatory=?,
                 manual_fields_json=?,
                 updated_by=?,
                 updated_at=?
               WHERE id=?''',
            (
                status,
                next_section,
                row['response_summary'] if response_summary is None else response_summary,
                materials,
                row['notes'] if notes is None else notes,
                row['is_mandatory'] if is_mandatory is None else (1 if is_mandatory else 0),
                json.dumps(sorted(manual_fields), ensure_ascii=False),
                user.id,
                timestamp,
                response_id,
            ),
        )
    return get_response(response_id, user)