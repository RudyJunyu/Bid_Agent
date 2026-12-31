"""Enterprise assets, immutable attachment versions, and project links."""
from __future__ import annotations

import json
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

BUSINESS_TZ = ZoneInfo('Asia/Shanghai')

from bid_agent.core.identity import Principal
from bid_agent.infrastructure.db_connection import table_exists
from bid_agent.repositories.platform import ForbiddenError, NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access

CATEGORIES = {
    'qualification', 'personnel', 'financial', 'performance', 'case', 'template', 'other',
}
STATUSES = {'draft', 'pending_review', 'active', 'expired', 'disabled'}
REVIEW_STATUSES = {'draft', 'pending_review', 'approved'}
VALIDITY_STATUSES = {'valid', 'expired'}
_DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')


def normalize_date_field(value: str | None, *, label: str = '日期') -> str | None:
    """Validate a calendar date field; empty means "not provided"."""
    text = str(value or '').strip()
    if not text:
        return None
    if not _DATE_RE.fullmatch(text):
        raise ValueError(f'{label}格式必须为 YYYY-MM-DD')
    try:
        date.fromisoformat(text)
    except ValueError as exc:
        raise ValueError(f'{label}不是有效日期：{text}') from exc
    return text


def ensure_member(user: Principal) -> None:
    """Organization library is visible to admins and project members."""
    if user.is_admin:
        return
    with transaction() as conn:
        row = conn.execute(
            'SELECT 1 FROM project_members WHERE user_id=?',
            (user.id,),
        ).fetchone()
    if not row:
        raise ForbiddenError('需要项目成员身份才能查看企业资产')


def ensure_writer(user: Principal) -> None:
    """Viewers and users without a project cannot change certificates or personnel files."""
    if user.is_admin:
        return
    with transaction() as conn:
        row = conn.execute(
            "SELECT 1 FROM project_members WHERE user_id=? AND role IN ('owner','editor')",
            (user.id,),
        ).fetchone()
    if not row:
        raise ForbiddenError('只有管理员或项目编辑可以修改企业资产')


def create_asset(
    user: Principal,
    *,
    category: str,
    title: str,
    subject_name: str = '',
    certificate_no: str = '',
    issuer: str = '',
    issued_on: str | None = None,
    expires_on: str | None = None,
    status: str = 'draft',
    review_notes: str = '',
    tags: list[str] | None = None,
    metadata: dict | None = None,
    organization_key: str = 'default',
) -> dict:
    if category not in CATEGORIES:
        raise ValueError(f'不支持的资产类别：{category}')
    if status not in STATUSES:
        raise ValueError(f'不支持的资产状态：{status}')
    title = (title or '').strip()
    if not title:
        raise ValueError('资产标题不能为空')
    issued_on = normalize_date_field(issued_on, label='发证日期')
    expires_on = normalize_date_field(expires_on, label='到期日期')
    ensure_writer(user)
    asset_id = new_id('ea')
    timestamp = now()
    review_status, enabled, validity_status = _initial_asset_state(status, expires_on)
    status = _project_status(review_status, enabled, validity_status, expires_on)
    with transaction(immediate=True) as conn:
        conn.execute(
            '''INSERT INTO enterprise_assets(
                id,organization_key,category,title,subject_name,certificate_no,issuer,
                issued_on,expires_on,status,review_notes,tags_json,metadata_json,
                created_by,created_at,updated_by,updated_at,
                review_status,enabled,validity_status)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            (
                asset_id, organization_key, category, title, subject_name or '',
                certificate_no or '', issuer or '', issued_on, expires_on, status,
                review_notes or '', json.dumps(tags or [], ensure_ascii=False),
                json.dumps(metadata or {}, ensure_ascii=False),
                user.id, timestamp, user.id, timestamp,
                review_status, 1 if enabled else 0, validity_status,
            ),
        )
    return get_asset(asset_id, user)


def update_asset(
    asset_id: str,
    user: Principal,
    *,
    title: str | None = None,
    subject_name: str | None = None,
    certificate_no: str | None = None,
    issuer: str | None = None,
    issued_on: str | None = None,
    expires_on: str | None = None,
    status: str | None = None,
    review_notes: str | None = None,
    tags: list[str] | None = None,
    metadata: dict | None = None,
    clear_expires_on: bool = False,
) -> dict:
    ensure_writer(user)
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM enterprise_assets WHERE id=?', (asset_id,)).fetchone()
        if not row:
            raise NotFoundError('企业资产不存在')
        requested_status = status if status is not None else None
        next_status_input = requested_status if requested_status is not None else row['status']
        if next_status_input not in STATUSES:
            raise ValueError(f'不支持的资产状态：{next_status_input}')
        if clear_expires_on:
            next_expires = None
        elif expires_on is not None:
            next_expires = normalize_date_field(expires_on, label='到期日期')
        else:
            next_expires = row['expires_on']
        next_issued = (
            normalize_date_field(issued_on, label='发证日期')
            if issued_on is not None else row['issued_on']
        )
        was_expired = (
            row['status'] == 'expired'
            or row['validity_status'] == 'expired'
            or _has_invalid_expiry(row['expires_on'])
            or _is_past(row['expires_on'])
        )
        if (
            was_expired
            and str(row['expires_on'] or '').strip()
            and next_expires is None
        ):
            raise ValueError('过期或到期日无效的资产不能清除原有到期日期；请提供合法且未过期的到期日期')
        if (
            next_status_input == 'active'
            and was_expired
            and not _has_known_unexpired(next_expires)
        ):
            raise ValueError('过期资产恢复可用需要提供合法且未过期的到期日期')
        next_review, next_enabled, next_validity, next_status = _resolve_asset_state(
            row, requested_status=requested_status, next_expires=next_expires,
        )
        conn.execute(
            '''UPDATE enterprise_assets SET
                 title=?, subject_name=?, certificate_no=?, issuer=?,
                 issued_on=?, expires_on=?, status=?, review_notes=?,
                 tags_json=?, metadata_json=?, updated_by=?, updated_at=?,
                 review_status=?, enabled=?, validity_status=?
               WHERE id=?''',
            (
                (title if title is not None else row['title']).strip() or row['title'],
                subject_name if subject_name is not None else row['subject_name'],
                certificate_no if certificate_no is not None else row['certificate_no'],
                issuer if issuer is not None else row['issuer'],
                next_issued,
                next_expires,
                next_status,
                review_notes if review_notes is not None else row['review_notes'],
                json.dumps(tags, ensure_ascii=False) if tags is not None else row['tags_json'],
                json.dumps(metadata, ensure_ascii=False) if metadata is not None else row['metadata_json'],
                user.id,
                timestamp,
                next_review,
                1 if next_enabled else 0,
                next_validity,
                asset_id,
            ),
        )
    return get_asset(asset_id, user)


def _asset_needs_expiry_refresh(row) -> bool:
    if not _expiry_marks_expired(row['expires_on']):
        return False
    expected = _project_status(row['review_status'], bool(row['enabled']), 'expired', row['expires_on'])
    return row['validity_status'] != 'expired' or row['status'] != expected


def get_asset(asset_id: str, user: Principal) -> dict:
    ensure_member(user)
    with transaction() as conn:
        initial = conn.execute('SELECT * FROM enterprise_assets WHERE id=?', (asset_id,)).fetchone()
    if not initial:
        raise NotFoundError('企业资产不存在')
    if _asset_needs_expiry_refresh(initial):
        # Short write transaction ONLY when this asset actually crosses its expiry boundary.
        with transaction(immediate=True) as wconn:
            _refresh_expired(wconn, initial)
    with transaction() as conn:
        row = conn.execute('SELECT * FROM enterprise_assets WHERE id=?', (asset_id,)).fetchone()
        if not row:
            raise NotFoundError('企业资产不存在')
        versions = [
            _decorate_version(conn, dict(item))
            for item in conn.execute(
                '''SELECT id,asset_id,version,file_name,media_type,sha256,size_bytes,
                          created_by,created_at,notes
                   FROM enterprise_asset_versions WHERE asset_id=? ORDER BY version DESC''',
                (asset_id,),
            ).fetchall()
        ]
        payload = _public_asset(row)
        payload['versions'] = versions
        payload['latest_version'] = versions[0] if versions else None
        payload['usable'] = _is_usable(payload)
        return payload


def list_assets(
    user: Principal,
    *,
    category: str | None = None,
    status: str | None = None,
    usable_only: bool = False,
    query: str | None = None,
    organization_key: str = 'default',
    limit: int = 200,
) -> list[dict]:
    ensure_member(user)
    expected_case = (
        "CASE WHEN review_status='draft' THEN 'draft' "
        "WHEN review_status='pending_review' THEN 'pending_review' "
        "WHEN enabled=0 THEN 'disabled' "
        "WHEN validity_status='expired' THEN 'expired' ELSE 'active' END"
    )
    today = _business_today().isoformat()
    with transaction() as conn:
        pending_refresh = conn.execute(
            f'''SELECT 1 FROM enterprise_assets WHERE organization_key=? AND (
                (validity_status!='expired' AND expires_on IS NOT NULL AND TRIM(expires_on)!='' AND expires_on < ?)
                OR status != {expected_case}
            ) LIMIT 1''',
            (organization_key, today),
        ).fetchone()
    if pending_refresh:
        # Refresh only when at least one row is stale, so read-only list calls take no global write lock.
        with transaction(immediate=True) as wconn:
            _refresh_all_expired(wconn, organization_key)
    with transaction() as conn:
        clauses = ['organization_key=?']
        params: list[object] = [organization_key]
        if category:
            clauses.append('category=?')
            params.append(category)
        if status:
            clauses.append('status=?')
            params.append(status)
        if query:
            like = f'%{query.strip()}%'
            clauses.append('(LOWER(title) LIKE LOWER(?) OR LOWER(subject_name) LIKE LOWER(?) '
                           'OR LOWER(certificate_no) LIKE LOWER(?) OR LOWER(issuer) LIKE LOWER(?))')
            params.extend([like, like, like, like])
        params.append(limit)
        rows = conn.execute(
            f'''SELECT * FROM enterprise_assets
                WHERE {' AND '.join(clauses)}
                ORDER BY updated_at DESC LIMIT ?''',
            params,
        ).fetchall()
        result = []
        for row in rows:
            item = _public_asset(row)
            latest = conn.execute(
                '''SELECT id,asset_id,version,file_name,media_type,sha256,size_bytes,
                          created_by,created_at,notes
                   FROM enterprise_asset_versions WHERE asset_id=?
                   ORDER BY version DESC LIMIT 1''',
                (item['id'],),
            ).fetchone()
            item['latest_version'] = _decorate_version(conn, dict(latest)) if latest else None
            item['usable'] = _is_usable(item)
            if usable_only and not item['usable']:
                continue
            result.append(item)
        return result


def list_identity_fields(user: Principal) -> list[dict]:
    """Return every asset's identity fields for dark-bid redaction.

    Deliberately unpaginated and field-limited: a page limit can leave older
    certificates or company names out of the redaction list, and dark-bid
    export must fail closed when this query fails.
    """
    ensure_member(user)
    with transaction() as conn:
        rows = conn.execute(
            '''SELECT subject_name, certificate_no FROM enterprise_assets
               WHERE TRIM(COALESCE(subject_name,''))!=''
                  OR TRIM(COALESCE(certificate_no,''))!='' '''
        ).fetchall()
    return [
        {
            'subject_name': row['subject_name'] or '',
            'certificate_no': row['certificate_no'] or '',
        }
        for row in rows
    ]


DARK_EXTRA_FIELD_KEYS = (
    'person_name', 'holder', 'legal_representative', 'contact_person',
    'contact_phone', 'phone', 'mobile', 'address', 'registered_address',
    'id_number', 'id_card', 'credit_code',
)
_METADATA_IDENTITY_KEYS = (
    'legal_representative', 'contact_person', 'contact_phone', 'phone',
    'mobile', 'address', 'registered_address',
)


def query_dark_identity_extra(conn) -> list[dict]:
    """Collect non-certificate identity values (persons, contacts, addresses, legacy company rows).

    Used by dark-bid export and the offline quality evaluator on a shared connection.
    Rejected parsed fields are excluded; fail-closed errors propagate to the caller.
    """
    extra: list[dict] = []
    placeholders = ', '.join('?' for _ in DARK_EXTRA_FIELD_KEYS)
    if table_exists(conn, 'enterprise_asset_fields'):
        rows = conn.execute(
            f'''SELECT field_key, value FROM enterprise_asset_fields
                WHERE status != 'rejected' AND field_key IN ({placeholders})
                  AND TRIM(COALESCE(value, '')) != '' ''',
            tuple(DARK_EXTRA_FIELD_KEYS),
        ).fetchall()
        for row in rows:
            extra.append({'kind': row['field_key'], 'value': row['value']})
    if table_exists(conn, 'enterprise_assets'):
        meta_rows = conn.execute(
            """SELECT metadata_json FROM enterprise_assets
                WHERE metadata_json IS NOT NULL AND TRIM(metadata_json) NOT IN ('', '{}')"""
        ).fetchall()
        for row in meta_rows:
            try:
                metadata = json.loads(row['metadata_json'] or '{}')
            except (TypeError, ValueError):
                continue
            if not isinstance(metadata, dict):
                continue
            for key in _METADATA_IDENTITY_KEYS:
                if metadata.get(key):
                    extra.append({'kind': key, 'value': metadata[key]})
    if table_exists(conn, 'companies'):
        company_columns = (
            'company_name', 'short_name', 'credit_code', 'legal_representative',
            'address', 'contact_person', 'contact_phone',
        )
        for row in conn.execute(
            f'SELECT {", ".join(company_columns)} FROM companies'
        ).fetchall():
            for key in company_columns:
                if row[key]:
                    extra.append({'kind': key, 'value': row[key]})
    if table_exists(conn, 'company_qualifications'):
        for row in conn.execute(
            """SELECT certificate_no FROM company_qualifications
                WHERE TRIM(COALESCE(certificate_no, '')) != ''"""
        ).fetchall():
            extra.append({'kind': 'certificate_no', 'value': row['certificate_no']})
    if table_exists(conn, 'company_personnel'):
        for row in conn.execute(
            """SELECT name FROM company_personnel
                WHERE TRIM(COALESCE(name, '')) != ''"""
        ).fetchall():
            extra.append({'kind': 'person_name', 'value': row['name']})
    return extra


def list_dark_identity_extra(user: Principal) -> list[dict]:
    ensure_member(user)
    with transaction() as conn:
        return query_dark_identity_extra(conn)


def add_version(
    asset_id: str,
    user: Principal,
    *,
    stored: dict,
    notes: str = '',
) -> dict:
    ensure_writer(user)
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM enterprise_assets WHERE id=?', (asset_id,)).fetchone()
        if not row:
            raise NotFoundError('企业资产不存在')
        existing = conn.execute(
            'SELECT id FROM enterprise_asset_versions WHERE asset_id=? AND sha256=?',
            (asset_id, stored['sha256']),
        ).fetchone()
        if existing:
            version = conn.execute(
                'SELECT * FROM enterprise_asset_versions WHERE id=?', (existing['id'],)
            ).fetchone()
            return dict(version)
        current = conn.execute(
            'SELECT COALESCE(MAX(version),0) AS max_version FROM enterprise_asset_versions WHERE asset_id=?',
            (asset_id,),
        ).fetchone()
        version_no = int(current['max_version'] or 0) + 1
        version_id = new_id('eav')
        conn.execute(
            '''INSERT INTO enterprise_asset_versions(
                id,asset_id,version,file_name,media_type,object_key,sha256,size_bytes,
                created_by,created_at,notes)
               VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
            (
                version_id, asset_id, version_no, stored['file_name'], stored['media_type'],
                stored['object_key'], stored['sha256'], stored['size_bytes'],
                user.id, timestamp, notes or '',
            ),
        )
        if version_no > 1 and (row['review_status'] or 'approved') == 'approved':
            # A replacement attachment invalidates the previous approval: master
            # data must be re-reviewed against the new current attachment.
            next_status = _project_status(
                'pending_review', bool(row['enabled']),
                row['validity_status'] or 'valid', row['expires_on'],
            )
            conn.execute(
                '''UPDATE enterprise_assets
                   SET review_status='pending_review', status=?,
                       updated_by=?, updated_at=?
                   WHERE id=?''',
                (next_status, user.id, timestamp, asset_id),
            )
        else:
            conn.execute(
                'UPDATE enterprise_assets SET updated_by=?, updated_at=? WHERE id=?',
                (user.id, timestamp, asset_id),
            )
        version = conn.execute(
            'SELECT * FROM enterprise_asset_versions WHERE id=?', (version_id,)
        ).fetchone()
        return dict(version)


def get_version(version_id: str, user: Principal) -> dict:
    ensure_member(user)
    with transaction() as conn:
        row = conn.execute(
            '''SELECT v.*, a.organization_key
               FROM enterprise_asset_versions v
               JOIN enterprise_assets a ON a.id=v.asset_id
               WHERE v.id=?''',
            (version_id,),
        ).fetchone()
        if not row:
            raise NotFoundError('资产附件版本不存在')
        return dict(row)


def link_to_project(project_id: str, asset_id: str, user: Principal) -> dict:
    timestamp = now()
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        asset = conn.execute('SELECT id FROM enterprise_assets WHERE id=?', (asset_id,)).fetchone()
        if not asset:
            raise NotFoundError('企业资产不存在')
        conn.execute(
            '''INSERT INTO project_asset_links(project_id,asset_id,linked_by,linked_at)
               VALUES(?,?,?,?)
               ON CONFLICT(project_id,asset_id) DO UPDATE SET
                 linked_by=excluded.linked_by, linked_at=excluded.linked_at''',
            (project_id, asset_id, user.id, timestamp),
        )
    return {'project_id': project_id, 'asset_id': asset_id, 'linked': True}


def unlink_from_project(project_id: str, asset_id: str, user: Principal) -> dict:
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        conn.execute(
            'DELETE FROM project_asset_links WHERE project_id=? AND asset_id=?',
            (project_id, asset_id),
        )
    return {'project_id': project_id, 'asset_id': asset_id, 'linked': False}


def _list_for_project_read_conn(
    conn, project_id: str, *, usable_only: bool = False, decorate: bool = False,
) -> list[dict]:
    """Read-only linked-asset query on a caller-owned connection.

    Skips nested write transactions and ``_refresh_all_expired`` writes (``usable``
    and ``expired`` are already computed from current date fields), and fetches
    latest version rows in one batched query instead of N+1 decorated lookups.
    """
    rows = conn.execute(
        '''SELECT a.*, l.linked_at, l.linked_by
           FROM project_asset_links l
           JOIN enterprise_assets a ON a.id=l.asset_id
           WHERE l.project_id=?
           ORDER BY l.linked_at DESC''',
        (project_id,),
    ).fetchall()
    result: list[dict] = []
    for row in rows:
        item = _public_asset(row)
        item['linked_at'] = row['linked_at']
        item['linked_by'] = row['linked_by']
        item['usable'] = _is_usable(item)
        if usable_only and not item['usable']:
            continue
        result.append(item)
    asset_ids = [str(item['id']) for item in result]
    latest_by_asset: dict[str, dict] = {}
    if asset_ids:
        placeholders = ','.join('?' for _ in asset_ids)
        for vrow in conn.execute(
            f'''SELECT id,asset_id,version,file_name,media_type,sha256,size_bytes,
                       created_by,created_at,notes
                FROM enterprise_asset_versions
                WHERE asset_id IN ({placeholders})
                ORDER BY asset_id, version DESC''',
            tuple(asset_ids),
        ).fetchall():
            latest_by_asset.setdefault(str(vrow['asset_id']), dict(vrow))
    for item in result:
        raw_latest = latest_by_asset.get(str(item['id']))
        item['latest_version'] = _decorate_version(conn, dict(raw_latest)) if (decorate and raw_latest) else raw_latest
    return result


def list_for_project(
    project_id: str,
    user: Principal,
    *,
    usable_only: bool = False,
    conn=None,
) -> list[dict]:
    if conn is not None:
        check_access(conn, project_id, user)
        return _list_for_project_read_conn(conn, project_id, usable_only=usable_only)
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user)
        _refresh_all_expired(conn, 'default')
        return _list_for_project_read_conn(conn, project_id, usable_only=usable_only, decorate=True)


def _decorate_version(conn, version: dict) -> dict:
    """Attach parse job state and parsed field counts to an immutable attachment version."""
    version_id = version['id']
    parse = conn.execute(
        '''SELECT parser_version,parse_method,chunk_count,field_count,created_at,updated_at
           FROM enterprise_asset_parses WHERE asset_version_id=?''',
        (version_id,),
    ).fetchone()
    job = conn.execute(
        '''SELECT id,status,progress,stage,error_code,error_message,updated_at
           FROM jobs WHERE asset_version_id=? ORDER BY created_at DESC,id DESC LIMIT 1''',
        (version_id,),
    ).fetchone()
    confirmed = 0
    if parse:
        confirmed_row = conn.execute(
            '''SELECT COUNT(*) AS total FROM enterprise_asset_fields
               WHERE asset_version_id=? AND status='confirmed' ''',
            (version_id,),
        ).fetchone()
        confirmed = int(confirmed_row['total'] or 0)
    if job and job['status'] != 'succeeded':
        status = job['status']
    elif parse:
        status = 'parsed'
    else:
        status = 'not_parsed'
    version.update({
        'parse_status': status,
        'parse_job_id': job['id'] if job else None,
        'parse_progress': int(job['progress'] or 0) if job else 0,
        'parse_stage': job['stage'] if job else None,
        'parse_error': job['error_message'] if job and job['status'] in {'failed', 'retry_wait'} else None,
        'parsed_at': parse['created_at'] if parse else None,
        'parser_version': parse['parser_version'] if parse else None,
        'parse_method': parse['parse_method'] if parse else None,
        'chunk_count': int(parse['chunk_count'] or 0) if parse else 0,
        'field_count': int(parse['field_count'] or 0) if parse else 0,
        'field_confirmed_count': confirmed,
    })
    return version


def _public_asset(row) -> dict:
    item = dict(row)
    item['tags'] = json.loads(item.pop('tags_json') or '[]')
    item['metadata'] = json.loads(item.pop('metadata_json') or '{}')
    item['enabled'] = bool(item.get('enabled'))
    item['review_status'] = item.get('review_status') or 'approved'
    item['validity_status'] = item.get('validity_status') or 'valid'
    item['expired'] = (
        item.get('status') == 'expired'
        or item.get('validity_status') == 'expired'
        or _is_past(item.get('expires_on'))
        or _has_invalid_expiry(item.get('expires_on'))
    )
    return item


def _is_usable(asset: dict) -> bool:
    if asset.get('review_status') != 'approved':
        return False
    if not asset.get('enabled'):
        return False
    if asset.get('validity_status') != 'valid':
        return False
    if _has_invalid_expiry(asset.get('expires_on')):
        return False
    if _is_past(asset.get('expires_on')):
        return False
    return True


def _expiry_marks_expired(expires_on: str | None) -> bool:
    return _has_invalid_expiry(expires_on) or _is_past(expires_on)


def _project_status(
    review_status: str,
    enabled: bool,
    validity_status: str,
    expires_on: str | None,
) -> str:
    """Project separate review/enabled/validity dimensions to the legacy status."""
    if review_status == 'draft':
        return 'draft'
    if review_status == 'pending_review':
        return 'pending_review'
    if not enabled:
        return 'disabled'
    if validity_status == 'expired' or _expiry_marks_expired(expires_on):
        return 'expired'
    return 'active'


def _initial_asset_state(status: str, expires_on: str | None) -> tuple[str, bool, str]:
    validity = 'expired' if _expiry_marks_expired(expires_on) else 'valid'
    if status == 'draft':
        return 'draft', False, validity
    if status == 'pending_review':
        return 'pending_review', False, validity
    if status == 'disabled':
        return 'approved', False, validity
    if status == 'expired':
        # Explicit creation as expired keeps the manual expired mark regardless
        # of the supplied expiry date, matching the update path.
        return 'approved', True, 'expired'
    return 'approved', True, validity


def _resolve_asset_state(
    row,
    *,
    requested_status: str | None,
    next_expires: str | None,
) -> tuple[str, bool, str, str]:
    current_review = row['review_status']
    if current_review not in REVIEW_STATUSES:
        current_review = 'approved'
    current_enabled = bool(row['enabled'])
    current_validity = row['validity_status']
    if current_validity not in VALIDITY_STATUSES:
        current_validity = 'valid'
    expiry_changed = (
        str(next_expires or '').strip() != str(row['expires_on'] or '').strip()
    )
    if requested_status == 'expired':
        validity = 'expired'
    elif requested_status == 'active':
        # Explicit activation is the recovery action: a known future date clears
        # a manual expired mark, while other inputs never silently reactivate.
        if _expiry_marks_expired(next_expires):
            validity = 'expired'
        elif _parse_expiry_date(next_expires) is not None:
            validity = 'valid'
        else:
            validity = current_validity
    elif expiry_changed or _expiry_marks_expired(next_expires):
        if _expiry_marks_expired(next_expires):
            validity = 'expired'
        elif _parse_expiry_date(next_expires) is not None:
            validity = 'valid'
        else:
            validity = current_validity
    else:
        # Ordinary edits or review/enabled transitions must preserve a manual
        # expired mark even when expires_on is still a future date.
        validity = current_validity
    if requested_status is None:
        review, enabled = current_review, current_enabled
    elif requested_status == 'active':
        review, enabled = 'approved', True
    elif requested_status == 'disabled':
        review, enabled = current_review, False
    elif requested_status == 'expired':
        # Marking expired only changes validity; review/enabled stay untouched.
        review, enabled = current_review, current_enabled
    elif requested_status == 'draft':
        review, enabled = 'draft', current_enabled
    elif requested_status == 'pending_review':
        review, enabled = 'pending_review', current_enabled
    else:
        raise ValueError(f'不支持的资产状态：{requested_status}')
    status = _project_status(review, enabled, validity, next_expires)
    return review, enabled, validity, status


def _business_today() -> date:
    return datetime.now(BUSINESS_TZ).date()


def _parse_expiry_date(expires_on: str | None) -> date | None:
    text = str(expires_on or '').strip()
    if not text or not _DATE_RE.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _has_invalid_expiry(expires_on: str | None) -> bool:
    text = str(expires_on or '').strip()
    return bool(text) and _parse_expiry_date(text) is None


def _has_known_unexpired(expires_on: str | None) -> bool:
    day = _parse_expiry_date(expires_on)
    if day is None:
        return False
    return day >= _business_today()


def _is_past(expires_on: str | None) -> bool:
    day = _parse_expiry_date(expires_on)
    if day is None:
        return False
    # Certificate is usable through the expiry calendar day in Asia/Shanghai.
    return day < _business_today()


def _refresh_expired(conn, row) -> None:
    if not _expiry_marks_expired(row['expires_on']):
        return
    next_status = _project_status(
        row['review_status'], bool(row['enabled']), 'expired', row['expires_on'],
    )
    if row['validity_status'] == 'expired' and row['status'] == next_status:
        return
    conn.execute(
        '''UPDATE enterprise_assets
           SET status=?, validity_status='expired', updated_at=?
           WHERE id=?''',
        (next_status, now(), row['id']),
    )


def _refresh_all_expired(conn, organization_key: str) -> None:
    today = _business_today().isoformat()
    conn.execute(
        '''UPDATE enterprise_assets
           SET validity_status='expired',
               status=CASE
                   WHEN review_status='draft' THEN 'draft'
                   WHEN review_status='pending_review' THEN 'pending_review'
                   WHEN enabled=0 THEN 'disabled'
                   ELSE 'expired'
               END,
               updated_at=?
           WHERE organization_key=? AND validity_status!='expired'
             AND expires_on IS NOT NULL AND TRIM(expires_on)!=''
             AND expires_on < ?''',
        (now(), organization_key, today),
    )
    # Repair already-upgraded rows whose validity dimension was backfilled
    # without synchronizing the legacy status projection.
    conn.execute(
        '''UPDATE enterprise_assets
           SET status=CASE
               WHEN review_status='draft' THEN 'draft'
               WHEN review_status='pending_review' THEN 'pending_review'
               WHEN enabled=0 THEN 'disabled'
               WHEN validity_status='expired' THEN 'expired'
               ELSE 'active'
           END
           WHERE organization_key=? AND status != CASE
               WHEN review_status='draft' THEN 'draft'
               WHEN review_status='pending_review' THEN 'pending_review'
               WHEN enabled=0 THEN 'disabled'
               WHEN validity_status='expired' THEN 'expired'
               ELSE 'active'
           END''',
        (organization_key,),
    )
