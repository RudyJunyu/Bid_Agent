"""Persist B07 requirement drafts linked to immutable document versions."""
import json

from bid_agent.repositories.platform import NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access, get_version


def public_item(row) -> dict:
    item = dict(row)
    item['source_refs'] = json.loads(item.pop('source_refs_json') or '[]')
    return item


def _draft_key(category: str, field_key: str | None, title: str) -> str:
    token = (field_key or '').strip() or ''.join((title or '').split())[:80]
    return f'{category}\0{token}'


_HUMAN_REVIEW = {'confirmed', 'rejected', 'conflict'}


def _existing_rank(row) -> tuple:
    status = row['review_status'] or 'draft'
    priority = 3 if status in {'confirmed', 'rejected'} else 2 if status == 'draft' else 1
    return (priority, row['updated_at'] or '', row['created_at'] or '', row['id'])


def _select_latest_extractor(rows) -> str | None:
    """Choose the active extraction version, ignoring stale conflict shells.

    A previous buggy re-extract could mark hundreds of old rows as conflict and
    stamp ``updated_at`` later than the fresh run.  Conflict rows are preserved
    for audit but must not steal "latest extractor" selection from the version
    that owns active (draft/confirmed/rejected) rows.  If a version only has
    conflict rows, fall back to all rows so legacy data stays readable.
    """
    if not rows:
        return None
    active = [row for row in rows if (row['review_status'] or 'draft') != 'conflict']
    pool = active or list(rows)
    stats: dict[str, tuple] = {}
    for row in pool:
        version = row['extractor_version']
        updated, created = row['updated_at'] or '', row['created_at'] or ''
        count, max_updated, max_created = stats.get(version, (0, '', ''))
        stats[version] = (
            count + 1,
            updated if updated > max_updated else max_updated,
            created if created > max_created else max_created,
        )
    version, (count, max_updated, max_created) = max(
        stats.items(),
        key=lambda entry: (
            entry[1][1], entry[1][2], entry[1][0], entry[0],
        ),
    )
    return version


def replace_drafts(*, project_id: str, document_version_id: str, job_id: str | None,
                   items: list[dict], user, extractor_version: str) -> list[dict]:
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        version = conn.execute(
            '''SELECT v.id FROM document_versions v
               JOIN documents d ON d.id=v.document_id
               WHERE v.id=? AND d.project_id=?''',
            (document_version_id, project_id),
        ).fetchone()
        if not version:
            raise NotFoundError('文档版本不存在')
        existing_rows = conn.execute(
                'SELECT * FROM requirement_items WHERE document_version_id=?',
                (document_version_id,),
            ).fetchall()
        existing: dict[str, object] = {}
        for row in existing_rows:
            key = _draft_key(row['category'], row['field_key'], row['title'])
            current = existing.get(key)
            if current is None or _existing_rank(row) > _existing_rank(current):
                existing[key] = row
        existing_by_id = {row['id']: row for row in existing_rows}
        timestamp = now()
        saved: list[str] = []
        saved_set: set[str] = set()
        used_previous_ids: set[str] = set()

        def remember(row_id: str) -> None:
            if row_id not in saved_set:
                saved.append(row_id)
                saved_set.add(row_id)

        for item in items:
            key = _draft_key(item['category'], item.get('field_key'), item['title'])
            previous = existing.get(key)
            if previous is not None and previous['id'] in used_previous_ids:
                previous = None
            if previous is None and item.get('id'):
                # Identity upgrades (e.g. scoring dimension/clause added to the
                # field_key) keep the persisted row id so its evidence and
                # response links survive the key change.
                candidate = existing_by_id.get(item['id'])
                if (
                    candidate
                    and candidate['id'] not in used_previous_ids
                    and (candidate['review_status'] or 'draft') not in _HUMAN_REVIEW
                ):
                    previous = candidate
            if previous and (previous['review_status'] or 'draft') in _HUMAN_REVIEW:
                # Keep the human decision and the id that matrix rows point at.
                conn.execute(
                    '''UPDATE requirement_items
                       SET extractor_version=?, job_id=?, updated_at=?
                       WHERE id=?''',
                    (extractor_version, job_id, timestamp, previous['id']),
                )
                used_previous_ids.add(previous['id'])
                remember(previous['id'])
                continue
            if previous:
                conn.execute(
                    '''UPDATE requirement_items
                       SET job_id=?, category=?, field_key=?, title=?, raw_text=?,
                           normalized_value=?, confidence=?, source_refs_json=?,
                           review_status=?, review_note=?, extractor_version=?, updated_at=?
                       WHERE id=?''',
                    (
                        job_id, item['category'], item.get('field_key'), item['title'], item['raw_text'],
                        item.get('normalized_value'), float(item.get('confidence') or 0),
                        json.dumps(item.get('source_refs') or [], ensure_ascii=False),
                        item.get('review_status') or previous['review_status'] or 'draft',
                        item.get('review_note') or '',
                        extractor_version, timestamp, previous['id'],
                    ),
                )
                used_previous_ids.add(previous['id'])
                remember(previous['id'])
                continue
            item_id = item.get('id') or new_id('req')
            while item_id in existing_by_id:
                item_id = new_id('req')
            conn.execute(
                '''INSERT INTO requirement_items(
                    id,project_id,document_version_id,job_id,category,field_key,title,raw_text,
                    normalized_value,confidence,review_status,review_note,source_refs_json,
                    extractor_version,created_at,updated_at
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                (
                    item_id, project_id, document_version_id, job_id,
                    item['category'], item.get('field_key'), item['title'], item['raw_text'],
                    item.get('normalized_value'), float(item.get('confidence') or 0),
                    item.get('review_status') or 'draft',
                    item.get('review_note') or '',
                    json.dumps(item.get('source_refs') or [], ensure_ascii=False),
                    extractor_version, item.get('created_at') or timestamp,
                    item.get('updated_at') or timestamp,
                ),
            )
            existing_by_id[item_id] = {'id': item_id, 'review_status': item.get('review_status') or 'draft'}
            remember(item_id)

        # Human review decisions must survive re-extraction even when the new
        # extractor no longer emits that exact key. Move them into the active
        # extractor version so they do not disappear from "current" lists.
        for row in existing_rows:
            row_id = row['id']
            if row_id in saved_set:
                continue
            if (row['review_status'] or 'draft') not in {'confirmed', 'rejected'}:
                continue
            conn.execute(
                '''UPDATE requirement_items
                   SET extractor_version=?, job_id=?, updated_at=?
                   WHERE id=?''',
                (extractor_version, job_id, timestamp, row_id),
            )
            remember(row_id)

        # Never cascade-delete a draft that is still referenced by response history:
        # preserve it as conflict (in the active extractor version so the user can
        # reconcile it) instead of letting the response point at a hidden row.
        draft_rows = conn.execute(
            '''SELECT id FROM requirement_items
               WHERE document_version_id=? AND review_status='draft' ''',
            (document_version_id,),
        ).fetchall()
        for row in draft_rows:
            row_id = row['id']
            if row_id in saved_set:
                continue
            linked = conn.execute(
                'SELECT 1 FROM requirement_responses WHERE requirement_item_id=? LIMIT 1',
                (row_id,),
            ).fetchone()
            if not linked:
                continue
            conn.execute(
                '''UPDATE requirement_items
                   SET review_status='conflict', extractor_version=?, updated_at=?
                   WHERE id=?''',
                (extractor_version, timestamp, row_id),
            )
            remember(row_id)
        if saved:
            marks = ','.join('?' for _ in saved)
            conn.execute(
                f'''DELETE FROM requirement_items
                    WHERE document_version_id=? AND review_status='draft' AND id NOT IN ({marks})''',
                (document_version_id, *saved),
            )
        else:
            conn.execute(
                '''DELETE FROM requirement_items
                   WHERE document_version_id=? AND review_status='draft' ''',
                (document_version_id,),
            )
        saved = list(dict.fromkeys(saved))
        if not saved:
            return []
        rows = conn.execute(
            f'''SELECT * FROM requirement_items WHERE id IN ({','.join('?' for _ in saved)})
                ORDER BY category, created_at''',
            saved,
        ).fetchall()
        return [public_item(row) for row in rows]


def linked_response_requirement_ids(document_version_id: str, user) -> set[str]:
    """Requirement ids on this document version that still own response rows."""
    version = get_version(document_version_id, user)
    with transaction() as conn:
        check_access(conn, version['project_id'], user)
        rows = conn.execute(
            '''SELECT DISTINCT rr.requirement_item_id
               FROM requirement_responses rr
               JOIN requirement_items ri ON ri.id=rr.requirement_item_id
               WHERE ri.document_version_id=?''',
            (document_version_id,),
        ).fetchall()
        return {row['requirement_item_id'] for row in rows}


def _require_version_access(conn, document_version_id: str, user) -> None:
    version = conn.execute(
        '''SELECT d.project_id FROM document_versions v
           JOIN documents d ON d.id=v.document_id
           WHERE v.id=?''',
        (document_version_id,),
    ).fetchone()
    if not version:
        raise NotFoundError('文档版本不存在')
    check_access(conn, version['project_id'], user)


def _latest_extractor_version_conn(conn, document_version_id: str, user) -> str | None:
    _require_version_access(conn, document_version_id, user)
    rows = conn.execute(
        '''SELECT extractor_version, review_status, updated_at, created_at
           FROM requirement_items WHERE document_version_id=?''',
        (document_version_id,),
    ).fetchall()
    return _select_latest_extractor(rows)


def latest_extractor_version(document_version_id: str, user, *, conn=None) -> str | None:
    if conn is not None:
        return _latest_extractor_version_conn(conn, document_version_id, user)
    with transaction() as conn:
        return _latest_extractor_version_conn(conn, document_version_id, user)


def _list_for_version_conn(
    conn,
    document_version_id: str,
    user,
    category: str | None = None,
    extractor_version: str | None = None,
) -> list[dict]:
    _require_version_access(conn, document_version_id, user)
    clauses = ['document_version_id=?']
    params: list = [document_version_id]
    if category:
        clauses.append('category=?')
        params.append(category)
    if extractor_version:
        clauses.append('extractor_version=?')
        params.append(extractor_version)
    rows = conn.execute(
        f'''SELECT * FROM requirement_items WHERE {' AND '.join(clauses)}
            ORDER BY category, created_at''',
        params,
    ).fetchall()
    return [public_item(row) for row in rows]


def list_for_version(
    document_version_id: str,
    user,
    category: str | None = None,
    extractor_version: str | None = None,
    *,
    conn=None,
) -> list[dict]:
    if conn is not None:
        return _list_for_version_conn(
            conn, document_version_id, user, category, extractor_version,
        )
    with transaction() as conn:
        return _list_for_version_conn(
            conn, document_version_id, user, category, extractor_version,
        )


def list_latest_for_project(project_id: str, user) -> dict[str, list[dict]]:
    """Return the latest extractor's items for every version without N+1 queries."""
    with transaction() as conn:
        check_access(conn, project_id, user)
        legacy_rows = conn.execute(
            '''SELECT * FROM requirement_items WHERE project_id=?
               ORDER BY document_version_id,updated_at DESC,created_at DESC''',
            (project_id,),
        ).fetchall()
    rows_by_version: dict[str, list] = {}
    for row in legacy_rows:
        rows_by_version.setdefault(row['document_version_id'], []).append(row)
    grouped: dict[str, list[dict]] = {}
    for version_id, version_rows in rows_by_version.items():
        selected = _select_latest_extractor(version_rows)
        grouped[version_id] = [
            public_item(row)
            for row in version_rows
            if row['extractor_version'] == selected
        ]
        grouped[version_id].sort(
            key=lambda item: (item.get('category') or '', item.get('created_at') or '')
        )
    return grouped


def update_review(item_id: str, review_status: str, normalized_value: str | None, user) -> dict:
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM requirement_items WHERE id=?', (item_id,)).fetchone()
        if not row:
            raise NotFoundError('要求条目不存在')
        check_access(conn, row['project_id'], user, write=True)
        value = normalized_value if normalized_value is not None else row['normalized_value']
        conn.execute(
            '''UPDATE requirement_items
               SET review_status=?, review_note=?, normalized_value=?, updated_at=?
               WHERE id=?''',
            (review_status, '', value, now(), item_id),
        )
        return public_item(conn.execute('SELECT * FROM requirement_items WHERE id=?', (item_id,)).fetchone())
