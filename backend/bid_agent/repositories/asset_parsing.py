"""Persistence for parsed enterprise asset attachments and confirmed structured fields."""
from __future__ import annotations

import json

from bid_agent.repositories.platform import NotFoundError, new_id, now, transaction

FIELD_STATUSES = {'suggested', 'confirmed', 'rejected'}
DATE_FIELDS = {'issued_on', 'expires_on'}


def _public_field(row) -> dict:
    item = dict(row)
    item['source_refs'] = json.loads(item.pop('source_refs_json') or '[]')
    return item


def get_parse(version_id: str) -> dict | None:
    with transaction() as conn:
        row = conn.execute(
            'SELECT * FROM enterprise_asset_parses WHERE asset_version_id=?', (version_id,)
        ).fetchone()
    if not row:
        return None
    item = dict(row)
    item['result'] = json.loads(item.pop('result_json') or '{}')
    return item


def list_confirmed_fields(version_id: str) -> list[dict]:
    with transaction() as conn:
        rows = conn.execute(
            '''SELECT * FROM enterprise_asset_fields
               WHERE asset_version_id=? AND status='confirmed'
               ORDER BY field_key''',
            (version_id,),
        ).fetchall()
    return [_public_field(row) for row in rows]


def list_fields(version_id: str, user) -> dict:
    from bid_agent.repositories.assets import ensure_member

    ensure_member(user)
    with transaction() as conn:
        version = conn.execute(
            'SELECT id,asset_id,version,file_name FROM enterprise_asset_versions WHERE id=?',
            (version_id,),
        ).fetchone()
        if not version:
            raise NotFoundError('资产附件版本不存在')
        rows = conn.execute(
            '''SELECT * FROM enterprise_asset_fields
               WHERE asset_version_id=?
               ORDER BY CASE WHEN status='confirmed' THEN 0 WHEN status='suggested' THEN 1 ELSE 2 END,
                        field_key''',
            (version_id,),
        ).fetchall()
        parse = conn.execute(
            '''SELECT parser_version,parse_method,chunk_count,field_count,created_at,updated_at
               FROM enterprise_asset_parses WHERE asset_version_id=?''',
            (version_id,),
        ).fetchone()
    return {
        'asset_version_id': version['id'],
        'asset_id': version['asset_id'],
        'version': version['version'],
        'file_name': version['file_name'],
        'parsed': bool(parse),
        'parse': dict(parse) if parse else None,
        'fields': [_public_field(row) for row in rows],
    }


def write_parse_in_conn(
    conn,
    *,
    asset_id: str,
    asset_version_id: str,
    job_id: str | None,
    parser_version: str,
    parse_method: str,
    result: dict,
    chunk_count: int,
    fields: list[dict],
    timestamp: str | None = None,
) -> str:
    """Upsert one parse result and refresh suggested fields without overwriting human decisions."""
    stamp = timestamp or now()
    existing = conn.execute(
        'SELECT id FROM enterprise_asset_parses WHERE asset_version_id=?', (asset_version_id,)
    ).fetchone()
    payload = json.dumps(result, ensure_ascii=False)
    if existing:
        parse_id = existing['id']
        conn.execute(
            '''UPDATE enterprise_asset_parses
               SET job_id=?, parser_version=?, parse_method=?, result_json=?,
                   chunk_count=?, field_count=?, updated_at=?
               WHERE asset_version_id=?''',
            (job_id, parser_version, parse_method or '', payload, chunk_count,
             len(fields), stamp, asset_version_id),
        )
    else:
        parse_id = new_id('eap')
        conn.execute(
            '''INSERT INTO enterprise_asset_parses(
                id,asset_version_id,job_id,parser_version,parse_method,result_json,
                chunk_count,field_count,created_at,updated_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)''',
            (parse_id, asset_version_id, job_id, parser_version, parse_method or '', payload,
             chunk_count, len(fields), stamp, stamp),
        )

    existing_fields = {
        row['field_key']: dict(row)
        for row in conn.execute(
            'SELECT * FROM enterprise_asset_fields WHERE asset_version_id=?', (asset_version_id,)
        ).fetchall()
    }
    seen = set()
    for field in fields:
        key = str(field.get('field_key') or '').strip()
        if not key:
            continue
        seen.add(key)
        value = str(field.get('value') or '').strip()
        label = str(field.get('label') or key)
        refs = json.dumps(field.get('source_refs') or [], ensure_ascii=False)
        current = existing_fields.get(key)
        if current:
            if current['status'] == 'suggested':
                conn.execute(
                    '''UPDATE enterprise_asset_fields
                       SET label=?, value=?, source_refs_json=?, updated_at=?
                       WHERE id=?''',
                    (label, value, refs, stamp, current['id']),
                )
        else:
            conn.execute(
                '''INSERT INTO enterprise_asset_fields(
                    id,asset_id,asset_version_id,field_key,label,value,source_refs_json,
                    status,confirmed_by,confirmed_at,created_at,updated_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
                (new_id('eaf'), asset_id, asset_version_id, key, label, value, refs,
                 'suggested', None, None, stamp, stamp),
            )
    for key, current in existing_fields.items():
        if key not in seen and current['status'] == 'suggested':
            conn.execute('DELETE FROM enterprise_asset_fields WHERE id=?', (current['id'],))
    return parse_id


def update_field(field_id: str, user, *, value: str | None = None, status: str | None = None) -> dict:
    from bid_agent.repositories.assets import (
        _resolve_asset_state,
        ensure_writer,
        normalize_date_field,
    )

    ensure_writer(user)
    if status is not None and status not in FIELD_STATUSES:
        raise ValueError('字段状态必须是 suggested、confirmed 或 rejected')
    stamp = now()
    with transaction(immediate=True) as conn:
        row = conn.execute(
            'SELECT * FROM enterprise_asset_fields WHERE id=?', (field_id,)
        ).fetchone()
        if not row:
            raise NotFoundError('资产字段不存在')
        asset_row = conn.execute(
            'SELECT * FROM enterprise_assets WHERE id=?', (row['asset_id'],)
        ).fetchone()
        if not asset_row:
            raise NotFoundError('企业资产不存在')
        latest_version = conn.execute(
            '''SELECT id,version FROM enterprise_asset_versions
               WHERE asset_id=? ORDER BY version DESC LIMIT 1''',
            (row['asset_id'],),
        ).fetchone()
        is_current_version = bool(
            latest_version and latest_version['id'] == row['asset_version_id']
        )
        next_value = row['value'] if value is None else str(value).strip()[:500]
        next_status = status if status is not None else row['status']
        if next_status == 'confirmed' and not next_value:
            raise ValueError('确认字段需要非空值')
        if next_status == 'confirmed' and row['field_key'] in DATE_FIELDS:
            label = '到期日期' if row['field_key'] == 'expires_on' else '发证日期'
            next_value = normalize_date_field(next_value, label=label) or ''
        confirmed_by = row['confirmed_by']
        confirmed_at = row['confirmed_at']
        if next_status == 'confirmed':
            if row['status'] != 'confirmed' or value is not None:
                confirmed_by = user.id
                confirmed_at = stamp
        else:
            confirmed_by = None
            confirmed_at = None
        conn.execute(
            '''UPDATE enterprise_asset_fields
               SET value=?, status=?, confirmed_by=?, confirmed_at=?, updated_at=?
               WHERE id=?''',
            (next_value, next_status, confirmed_by, confirmed_at, stamp, field_id),
        )
        master_synced = False
        sync_blocked_reason = None
        if next_status == 'confirmed':
            if not is_current_version:
                # Historical attachment versions may be reviewed and annotated,
                # but only the current (latest) attachment may drive master data.
                sync_blocked_reason = (
                    '字段来自历史附件版本，仅保存校对记录，不同步资产主数据；请以最新附件的确认字段为准'
                )
            else:
                updates: dict[str, object] = {}
                field_key = row['field_key']
                if field_key in {'certificate_no', 'issuer', 'issued_on', 'expires_on'}:
                    updates[field_key] = next_value if (field_key not in DATE_FIELDS or next_value) else None
                elif field_key in {'holder', 'person_name'}:
                    updates['subject_name'] = next_value
                if field_key == 'expires_on':
                    next_expires = next_value or None
                    updates['expires_on'] = next_expires
                metadata = json.loads(asset_row['metadata_json'] or '{}')
                if field_key in {'contract_amount', 'counterparty', 'performance_period'}:
                    confirmed = dict(metadata.get('confirmed_fields') or {})
                    confirmed[field_key] = next_value
                    metadata['confirmed_fields'] = confirmed
                if updates or field_key in {'contract_amount', 'counterparty', 'performance_period'}:
                    sources = dict(metadata.get('master_field_sources') or {})
                    sources[field_key] = {
                        'asset_version_id': row['asset_version_id'],
                        'asset_version': int(latest_version['version']),
                        'field_id': row['id'],
                        'value': next_value,
                        'confirmed_by': confirmed_by,
                        'confirmed_at': confirmed_at,
                    }
                    metadata['master_field_sources'] = sources
                    updates['metadata_json'] = json.dumps(metadata, ensure_ascii=False)
                if updates:
                    next_expires = updates.get('expires_on', asset_row['expires_on'])
                    review, enabled, validity, status = _resolve_asset_state(
                        asset_row, requested_status=None, next_expires=next_expires,
                    )
                    updates.update({
                        'review_status': review,
                        'enabled': 1 if enabled else 0,
                        'validity_status': validity,
                        'status': status,
                    })
                    assignments = ', '.join(f'{column}=?' for column in updates)
                    params = list(updates.values()) + [user.id, stamp, asset_row['id']]
                    conn.execute(
                        f'''UPDATE enterprise_assets SET {assignments}, updated_by=?, updated_at=?
                            WHERE id=?''',
                        params,
                    )
                    master_synced = True
        updated = conn.execute(
            'SELECT * FROM enterprise_asset_fields WHERE id=?', (field_id,)
        ).fetchone()
    result = _public_field(updated)
    result['is_current_version'] = is_current_version
    result['master_synced'] = master_synced
    result['master_sync_blocked_reason'] = sync_blocked_reason
    return result