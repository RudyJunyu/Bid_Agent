"""Persist B07 requirement drafts linked to immutable document versions."""
import json

from bid_agent.core.waivers import requires_independent_rejection
from bid_agent.repositories import audit
from bid_agent.repositories.platform import (
    ConflictError,
    ForbiddenError,
    NotFoundError,
    new_id,
    now,
    transaction,
)
from bid_agent.repositories.workspace import check_access, get_version

VALID_REVIEW_STATUSES = {'draft', 'confirmed', 'rejected', 'conflict'}


def public_item(row) -> dict:
    item = dict(row)
    item['source_refs'] = json.loads(item.pop('source_refs_json') or '[]')
    item['rejection_approved'] = bool(item.get('rejection_approved', False))
    item['pending_rejection'] = item.get('pending_rejection')
    item['requires_rejection_approval'] = requires_independent_rejection(item)
    return item


def _attach_rejection_state_conn(conn, items: list[dict]) -> list[dict]:
    item_ids = [item['id'] for item in items if item.get('id')]
    if not item_ids:
        return items
    marks = ','.join('?' for _ in item_ids)
    pending_rows = conn.execute(
        f'''SELECT id, requirement_item_id, reason, requested_by, requested_at
            FROM requirement_rejection_requests
            WHERE requirement_item_id IN ({marks}) AND status='pending'
            ORDER BY requested_at DESC''',
        tuple(item_ids),
    ).fetchall()
    pending_by_item = {row['requirement_item_id']: dict(row) for row in pending_rows}
    req_ids = [item.get('rejection_request_id') for item in items if item.get('rejection_request_id')]
    approved_pairs: set[tuple[str, str]] = set()
    if req_ids:
        req_marks = ','.join('?' for _ in req_ids)
        for row in conn.execute(
            f'''SELECT id, requirement_item_id FROM requirement_rejection_requests
                WHERE id IN ({req_marks}) AND status='approved' ''',
            tuple(req_ids),
        ).fetchall():
            approved_pairs.add((row['id'], row['requirement_item_id']))
    for item in items:
        item['pending_rejection'] = pending_by_item.get(item['id'])
        item['rejection_approved'] = (
            item.get('review_status') == 'rejected'
            and (item.get('rejection_request_id'), item['id']) in approved_pairs
        )
    return items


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

        # Unmatched historical confirmed/rejected rows are preserved in storage
        # for audit (extractor_version=None / 'all'), but MUST NOT be re-stamped
        # into the current extractor batch: a row that this batch did not emit
        # (e.g. a false-positive title or hallucinated clause removed on the next
        # pass) would otherwise become a "ghost" current requirement and pollute
        # review findings. Matched rows above already keep their id/status.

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
    items = [public_item(row) for row in rows]
    return _attach_rejection_state_conn(conn, items)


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
    with transaction() as conn:
        _attach_rejection_state_conn(conn, [item for rows in grouped.values() for item in rows])
    return grouped


def _cancel_pending_rejections_conn(conn, item_id: str, user, timestamp: str, reason: str) -> int:
    pending = conn.execute(
        "SELECT id FROM requirement_rejection_requests WHERE requirement_item_id=? AND status='pending'",
        (item_id,),
    ).fetchall()
    if not pending:
        return 0
    conn.execute(
        "UPDATE requirement_rejection_requests SET status='cancelled', decided_by=?, decided_at=?, decision_note=? "
        "WHERE requirement_item_id=? AND status='pending'",
        (user.id, timestamp, reason, item_id),
    )
    return len(pending)


def _invalidate_bids_for_requirement_change(
    conn, row, user, *, reason: str, detail: dict,
) -> None:
    """Revoke approvals on all bids bound to this tender version and reopen check."""
    from bid_agent.repositories import reviews

    project_id = row['project_id']
    document_version_id = row['document_version_id']
    if document_version_id:
        bid_rows = conn.execute(
            'SELECT id FROM bid_versions WHERE project_id=? AND document_version_id=?',
            (project_id, document_version_id),
        ).fetchall()
    else:
        bid_rows = conn.execute(
            'SELECT id FROM bid_versions WHERE project_id=?', (project_id,),
        ).fetchall()
    for bid in bid_rows:
        reviews.revoke_approved_runs_for_bid(
            conn,
            project_id=project_id,
            bid_version_id=bid['id'],
            actor=user,
            section_id=None,
            reason=reason,
            change='requirement_review',
            detail=detail,
        )
    reviews.reopen_check_stage(
        conn,
        project_id=project_id,
        actor=user,
        notes=reason,
        reason_code='requirement_review_changed',
    )


def _get_item_row_conn(conn, item_id: str):
    row = conn.execute('SELECT * FROM requirement_items WHERE id=?', (item_id,)).fetchone()
    if not row:
        raise NotFoundError('要求条目不存在')
    return row


def _fresh_item_conn(conn, item_id: str) -> dict:
    item = public_item(conn.execute('SELECT * FROM requirement_items WHERE id=?', (item_id,)).fetchone())
    return _attach_rejection_state_conn(conn, [item])[0]


def update_review(
    item_id: str,
    review_status: str,
    normalized_value: str | None,
    user,
    review_note: str | None = None,
) -> dict:
    """Direct requirement review for ordinary items; protected rejection goes via request flow."""
    if review_status not in VALID_REVIEW_STATUSES:
        raise ValueError(f'非法要求审核状态：{review_status}')
    clean_note = str(review_note or '').strip()
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = _get_item_row_conn(conn, item_id)
        check_access(conn, row['project_id'], user, write=True)
        if review_status == 'rejected':
            if requires_independent_rejection(public_item(row)):
                raise ValueError(
                    '资格、否决、强制/★/▲或含证明义务的要求不能直接驳回；'
                    '请提交驳回审批申请并由另一名项目 owner 或管理员独立审批'
                )
            note_to_store = clean_note or str(row['review_note'] or '').strip()
            if not note_to_store:
                raise ValueError('驳回要求必须填写非空理由（review_note）')
        else:
            note_to_store = clean_note
        value = normalized_value if normalized_value is not None else row['normalized_value']
        status_changed = review_status != row['review_status']
        value_changed = value != row['normalized_value']
        changed = status_changed or value_changed
        cancelled_count = _cancel_pending_rejections_conn(
            conn, item_id, user, timestamp, '要求审核状态被直接更新，自动取消待审驳回申请',
        )
        conn.execute(
            '''UPDATE requirement_items
               SET review_status=?, review_note=?, normalized_value=?, rejection_request_id=NULL,
                   updated_at=?
               WHERE id=?''',
            (review_status, note_to_store, value, timestamp, item_id),
        )
        if changed:
            _invalidate_bids_for_requirement_change(
                conn,
                row,
                user,
                reason='要求审核状态或规范值变更，原审查批准失效',
                detail={
                    'requirement_item_id': item_id,
                    'from_status': row['review_status'],
                    'to_status': review_status,
                    'value_changed': value_changed,
                },
            )
        audit.record(
            actor=user,
            action='requirement.review_updated',
            object_type='requirement_item',
            object_id=item_id,
            summary=f'要求审核状态 {row["review_status"]} → {review_status}',
            project_id=row['project_id'],
            detail={
                'from_status': row['review_status'],
                'to_status': review_status,
                'value_changed': value_changed,
                'review_note': note_to_store,
                'cancelled_rejection_requests': cancelled_count,
            },
            conn=conn,
        )
        return _fresh_item_conn(conn, item_id)


def request_rejection(item_id: str, reason: str, user) -> dict:
    """Submit a reasoned rejection request for any requirement (incl. protected ones)."""
    clean_reason = str(reason or '').strip()
    if not clean_reason:
        raise ValueError('提交驳回申请必须填写非空理由 reason')
    timestamp = now()
    with transaction(immediate=True) as conn:
        row = _get_item_row_conn(conn, item_id)
        check_access(conn, row['project_id'], user, write=True)
        if row['review_status'] == 'rejected':
            raise ValueError('该要求已是驳回状态，无需重复提交驳回申请')
        pending = conn.execute(
            "SELECT id FROM requirement_rejection_requests WHERE requirement_item_id=? AND status='pending'",
            (item_id,),
        ).fetchone()
        if pending:
            raise ConflictError('该要求已有待审批的驳回申请，请先处理该申请')
        req_id = new_id('rrej')
        conn.execute(
            '''INSERT INTO requirement_rejection_requests(
                id, project_id, requirement_item_id, reason, requested_by, requested_at,
                status, decided_by, decided_at, decision_note
            ) VALUES(?,?,?,?,?,?,'pending',NULL,NULL,'')''',
            (req_id, row['project_id'], item_id, clean_reason, user.id, timestamp),
        )
        audit.record(
            actor=user,
            action='requirement.rejection_requested',
            object_type='requirement_rejection_request',
            object_id=req_id,
            summary='提交要求驳回审批申请',
            project_id=row['project_id'],
            detail={'requirement_item_id': item_id, 'reason': clean_reason},
            conn=conn,
        )
        req_row = conn.execute(
            'SELECT * FROM requirement_rejection_requests WHERE id=?', (req_id,),
        ).fetchone()
        return {**dict(req_row), 'item': _fresh_item_conn(conn, item_id)}


def decide_rejection_request(
    request_id: str,
    decision: str,
    note: str | None,
    user,
) -> dict:
    """Independent owner/admin decision on a rejection request (never self-approve)."""
    if decision not in {'approved', 'rejected'}:
        raise ValueError('decision 必须是 approved 或 rejected')
    clean_note = str(note or '').strip()
    timestamp = now()
    with transaction(immediate=True) as conn:
        req = conn.execute(
            'SELECT * FROM requirement_rejection_requests WHERE id=?', (request_id,),
        ).fetchone()
        if not req:
            raise NotFoundError('驳回申请不存在')
        row = _get_item_row_conn(conn, req['requirement_item_id'])
        check_access(conn, req['project_id'], user, write=True, owner=True)
        if user.id == req['requested_by']:
            raise ForbiddenError('申请人不能审批自己的驳回申请，须由另一名项目 owner 或管理员独立审批')
        if req['status'] != 'pending':
            raise ConflictError('该驳回申请已处理，不能重复审批')
        if row['review_status'] == 'rejected':
            raise ConflictError('该要求当前已是驳回状态，无需重复审批驳回')

        if decision == 'rejected':
            conn.execute(
                "UPDATE requirement_rejection_requests SET status='rejected', decided_by=?, decided_at=?, decision_note=? WHERE id=?",
                (user.id, timestamp, clean_note, request_id),
            )
            audit.record(
                actor=user,
                action='requirement.rejection_declined',
                object_type='requirement_rejection_request',
                object_id=request_id,
                summary='驳回申请未获批准，要求保持有效',
                project_id=req['project_id'],
                detail={'requirement_item_id': row['id'], 'reason': req['reason'], 'note': clean_note},
                conn=conn,
            )
        else:
            note_value = str(req['reason'])
            if clean_note:
                note_value = f'{note_value}；独立审批备注：{clean_note}'
            conn.execute(
                '''UPDATE requirement_items
                   SET review_status='rejected', review_note=?, rejection_request_id=?, updated_at=?
                   WHERE id=?''',
                (note_value, request_id, timestamp, row['id']),
            )
            conn.execute(
                "UPDATE requirement_rejection_requests SET status='approved', decided_by=?, decided_at=?, decision_note=? WHERE id=?",
                (user.id, timestamp, clean_note, request_id),
            )
            _invalidate_bids_for_requirement_change(
                conn,
                row,
                user,
                reason='要求经双人独立审批驳回，原审查批准失效',
                detail={
                    'requirement_item_id': row['id'],
                    'rejection_request_id': request_id,
                    'requested_by': req['requested_by'],
                    'decided_by': user.id,
                },
            )
            audit.record(
                actor=user,
                action='requirement.rejection_approved',
                object_type='requirement_rejection_request',
                object_id=request_id,
                summary='要求经独立审批予以驳回',
                project_id=req['project_id'],
                detail={
                    'requirement_item_id': row['id'],
                    'reason': req['reason'],
                    'requested_by': req['requested_by'],
                    'note': clean_note,
                },
                conn=conn,
            )
        updated_req = conn.execute(
            'SELECT * FROM requirement_rejection_requests WHERE id=?', (request_id,),
        ).fetchone()
        return {**dict(updated_req), 'item': _fresh_item_conn(conn, row['id'])}


def list_rejection_requests_for_version(
    document_version_id: str,
    user,
    *,
    status: str | None = None,
) -> list[dict]:
    get_version(document_version_id, user)
    clauses = ['ri.document_version_id=?']
    params: list = [document_version_id]
    if status:
        if status not in {'pending', 'approved', 'rejected', 'cancelled'}:
            raise ValueError(f'非法驳回申请状态：{status}')
        clauses.append('rr.status=?')
        params.append(status)
    with transaction() as conn:
        rows = conn.execute(
            f'''SELECT rr.* FROM requirement_rejection_requests rr
                JOIN requirement_items ri ON ri.id=rr.requirement_item_id
                WHERE {' AND '.join(clauses)}
                ORDER BY rr.requested_at DESC''',
            tuple(params),
        ).fetchall()
        return [dict(row) for row in rows]
