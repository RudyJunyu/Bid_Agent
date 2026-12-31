"""Transactional job state and lease fencing; workers poll the jobs table (outbox_events is an audit ledger)."""
import hashlib
import json
import time

from bid_agent.repositories.platform import ConflictError, NotFoundError, new_id, now, transaction
from bid_agent.repositories.workspace import check_access

TERMINAL = {'succeeded', 'failed', 'cancelled'}
LEASE_SECONDS = 60


def _event(conn, job_id: str, event_type: str, **payload) -> None:
    conn.execute('INSERT INTO job_events(job_id,event_type,payload_json,created_at) VALUES(?,?,?,?)',
                 (job_id, event_type, json.dumps(payload, ensure_ascii=False), now()))


def _enqueue(conn, job_id: str, available_at: float = 0) -> None:
    conn.execute('INSERT INTO outbox_events(id,job_id,available_at,created_at) VALUES(?,?,?,?)',
                 (new_id('evt'), job_id, available_at, now()))


def public_job(row) -> dict:
    result = dict(row)
    result['options'] = json.loads(result.pop('options_json'))
    for field in ('lease_token', 'lease_expires_at', 'request_hash'):
        result.pop(field, None)
    result['retryable'] = bool(result['retryable'])
    return result


def _create_job_in_conn(
    conn,
    project_id: str,
    document_version_id: str | None,
    kind: str,
    options: dict,
    idempotency_key: str,
    user,
    *,
    asset_version_id: str | None = None,
    request_payload: dict | None = None,
) -> tuple[dict, bool]:
    if request_payload is not None:
        request_content = request_payload
    else:
        request_content = {'version_id': document_version_id, 'options': options}
        if asset_version_id is not None:
            request_content['asset_version_id'] = asset_version_id
        if kind != 'parse':
            request_content['kind'] = kind
    canonical = json.dumps(request_content, sort_keys=True, separators=(',', ':'))
    digest = hashlib.sha256(canonical.encode()).hexdigest()
    check_access(conn, project_id, user, write=True)
    existing = conn.execute('SELECT * FROM jobs WHERE project_id=? AND idempotency_key=?',
                            (project_id, idempotency_key)).fetchone()
    if existing:
        if existing['request_hash'] != digest:
            raise ConflictError('幂等键已用于不同的任务参数或文档版本')
        return public_job(existing), False
    if asset_version_id is not None:
        active = conn.execute(
            '''SELECT id FROM jobs WHERE asset_version_id=? AND kind=?
               AND status IN ('queued','running','retry_wait','cancelling') LIMIT 1''',
            (asset_version_id, kind),
        ).fetchone()
        if active:
            raise ConflictError('该资产附件版本已有进行中的解析任务，请等待完成或先取消')
    job_id, timestamp = new_id('job'), now()
    conn.execute('''INSERT INTO jobs(id,project_id,document_version_id,kind,status,options_json,idempotency_key,
        request_hash,created_by,created_at,updated_at,asset_version_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)''',
        (job_id, project_id, document_version_id, kind, 'queued', json.dumps(options), idempotency_key, digest, user.id, timestamp, timestamp, asset_version_id))
    _event(conn, job_id, 'queued', status='queued', progress=0)
    # A database rollback also removes the message. Publish only after this transaction commits.
    _enqueue(conn, job_id)
    return public_job(conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()), True


def create_job(
    version_id: str,
    options: dict,
    idempotency_key: str,
    user,
    *,
    kind: str = 'parse',
) -> tuple[dict, bool]:
    with transaction(immediate=True) as conn:
        version = conn.execute('''SELECT d.project_id FROM document_versions v JOIN documents d ON d.id=v.document_id
            WHERE v.id=?''', (version_id,)).fetchone()
        if not version:
            raise NotFoundError('文档版本不存在')
        return _create_job_in_conn(
            conn, version['project_id'], version_id, kind, options, idempotency_key, user,
        )


def create_project_job(
    project_id: str,
    document_version_id: str,
    kind: str,
    options: dict,
    idempotency_key: str,
    user,
    *,
    request_payload: dict | None = None,
) -> tuple[dict, bool]:
    """Create a project-scoped job (e.g. section generation) bound to an owning document version."""
    with transaction(immediate=True) as conn:
        version = conn.execute('''SELECT dv.id FROM document_versions dv
            JOIN documents d ON d.id=dv.document_id
            WHERE dv.id=? AND d.project_id=?''', (document_version_id, project_id)).fetchone()
        if not version:
            raise NotFoundError('文档版本不存在或不属于当前项目')
        return _create_job_in_conn(
            conn, project_id, document_version_id, kind, options, idempotency_key, user,
            request_payload=request_payload,
        )


def find_project_job(project_id: str, idempotency_key: str, user) -> dict | None:
    """Look up an existing job by its project-scoped idempotency key."""
    with transaction() as conn:
        check_access(conn, project_id, user)
        row = conn.execute(
            'SELECT * FROM jobs WHERE project_id=? AND idempotency_key=?',
            (project_id, idempotency_key),
        ).fetchone()
        return public_job(row) if row else None


def create_asset_job(
    project_id: str,
    asset_version_id: str,
    kind: str,
    options: dict,
    idempotency_key: str,
    user,
) -> tuple[dict, bool]:
    """Create an asset attachment job only when the asset is linked to the project."""
    with transaction(immediate=True) as conn:
        check_access(conn, project_id, user, write=True)
        linked = conn.execute(
            '''SELECT v.id FROM enterprise_asset_versions v
               JOIN project_asset_links l ON l.asset_id=v.asset_id AND l.project_id=?
               WHERE v.id=?''',
            (project_id, asset_version_id),
        ).fetchone()
        if not linked:
            raise NotFoundError('资产附件版本不存在或尚未关联到当前项目')
        return _create_job_in_conn(
            conn, project_id, None, kind, options, idempotency_key, user,
            asset_version_id=asset_version_id,
        )


def active_jobs(project_id: str, kind: str) -> list[dict]:
    with transaction() as conn:
        rows = conn.execute(
            '''SELECT * FROM jobs WHERE project_id=? AND kind=?
               AND status IN ('queued','running','retry_wait','cancelling')
               ORDER BY created_at DESC''',
            (project_id, kind),
        ).fetchall()
        return [public_job(row) for row in rows]


def get_job(job_id: str, user, *, write=False) -> dict:
    with transaction() as conn:
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise NotFoundError('任务不存在')
        check_access(conn, row['project_id'], user, write=write)
        return public_job(row)


def list_jobs(project_id: str, user, limit: int = 100) -> list[dict]:
    with transaction() as conn:
        check_access(conn, project_id, user)
        return [public_job(row) for row in conn.execute('SELECT * FROM jobs WHERE project_id=? ORDER BY created_at DESC LIMIT ?',
                                                       (project_id, limit))]


def latest_version_job(
    version_id: str,
    user,
    *,
    kind: str,
    status: str | None = None,
) -> dict | None:
    where = 'j.document_version_id=? AND j.kind=?'
    params: list = [version_id, kind]
    if status is not None:
        where += ' AND j.status=?'
        params.append(status)
    with transaction() as conn:
        row = conn.execute(
            f'''SELECT j.* FROM jobs j JOIN document_versions v ON v.id=j.document_version_id
               JOIN documents d ON d.id=v.document_id
               WHERE {where} ORDER BY j.created_at DESC,j.id DESC LIMIT 1''',
            tuple(params),
        ).fetchone()
        if not row:
            return None
        check_access(conn, row['project_id'], user)
        return public_job(row)


def events(job_id: str, user, after: int, limit: int = 200) -> list[dict]:
    get_job(job_id, user)
    with transaction() as conn:
        return [{**dict(row), 'payload': json.loads(row['payload_json'])} for row in conn.execute(
            'SELECT sequence,event_type,payload_json,created_at FROM job_events WHERE job_id=? AND sequence>? ORDER BY sequence LIMIT ?',
            (job_id, after, limit))]


def get_result(job_id: str, user) -> dict:
    job = get_job(job_id, user)
    if job['status'] != 'succeeded':
        raise ConflictError('任务尚未成功完成')
    if job.get('kind') != 'parse':
        with transaction() as conn:
            row = conn.execute(
                "SELECT payload_json FROM job_events WHERE job_id=? AND event_type='succeeded' ORDER BY sequence DESC LIMIT 1",
                (job_id,),
            ).fetchone()
        payload = json.loads(row['payload_json']) if row else {}
        return payload.get('result') or {'job_id': job_id, 'status': 'succeeded'}
    with transaction() as conn:
        row = conn.execute('SELECT id,result_json,created_at FROM parsed_documents WHERE job_id=?', (job_id,)).fetchone()
        if not row:
            raise NotFoundError('解析结果不存在')
        return {'id': row['id'], 'created_at': row['created_at'], **json.loads(row['result_json'])}


def cancel_job(job_id: str, user) -> dict:
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise NotFoundError('任务不存在')
        check_access(conn, row['project_id'], user, write=True)
        if row['status'] in TERMINAL or row['status'] == 'cancelling':
            return public_job(row)
        status = 'cancelling' if row['status'] == 'running' else 'cancelled'
        conn.execute('UPDATE jobs SET status=?,stage=?,updated_at=? WHERE id=?', (status, status, now(), job_id))
        conn.execute("UPDATE outbox_events SET status='cancelled' WHERE job_id=? AND status IN ('pending','publishing')", (job_id,))
        _event(conn, job_id, status, status=status)
        return public_job(conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())


def retry_job(job_id: str, user, *, options: dict | None = None) -> dict:
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise NotFoundError('任务不存在')
        check_access(conn, row['project_id'], user, write=True)
        if row['status'] not in {'failed', 'cancelled'}:
            raise ConflictError('只有失败或已取消的任务可以重试')
        next_options = json.dumps(options, ensure_ascii=False) if options is not None else row['options_json']
        conn.execute('''UPDATE jobs SET status='queued',stage='queued',progress=0,lease_token=NULL,lease_expires_at=NULL,
            available_at=0,max_attempts=attempts+3,error_code=NULL,error_message=NULL,retryable=1,
            options_json=?,updated_at=? WHERE id=?''', (next_options, now(), job_id))
        _enqueue(conn, job_id)
        _event(conn, job_id, 'retried', status='queued', previous_attempts=row['attempts'])
        return public_job(conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())


def claim_next_job() -> dict | None:
    """Claim one due attempt atomically, including jobs published by older releases."""
    with transaction(immediate=True) as conn:
        row = conn.execute("""SELECT * FROM jobs WHERE status IN ('queued','retry_wait')
            AND available_at<=? ORDER BY created_at,id LIMIT 1""", (time.time(),)).fetchone()
        if not row:
            return None
        token = new_id('lease')
        conn.execute("""UPDATE jobs SET status='running',stage='starting',attempts=attempts+1,
            lease_token=?,lease_expires_at=?,updated_at=? WHERE id=?""",
            (token, time.time()+LEASE_SECONDS, now(), row['id']))
        # Keep the historic outbox rows for audit only; delivery is now the worker's own poll.
        conn.execute("""UPDATE outbox_events SET status='published',published_at=?,
            lease_token=NULL,lease_expires_at=NULL WHERE job_id=? AND status IN ('pending','publishing')""",
            (now(), row['id']))
        _event(conn, row['id'], 'running', status='running', attempt=row['attempts']+1)
        return dict(conn.execute('SELECT * FROM jobs WHERE id=?', (row['id'],)).fetchone())


def owned_job(job_id: str, token: str) -> dict | None:
    with transaction() as conn:
        row = conn.execute("""SELECT * FROM jobs WHERE id=? AND lease_token=?
            AND status IN ('running','cancelling') AND lease_expires_at>?""",
            (job_id, token, time.time())).fetchone()
        return dict(row) if row else None


def claim_job(job_id: str) -> dict | None:
    with transaction(immediate=True) as conn:
        row = conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row or row['status'] not in {'queued', 'retry_wait'} or row['available_at'] > time.time():
            return None
        token = new_id('lease')
        conn.execute('''UPDATE jobs SET status='running',stage='starting',attempts=attempts+1,lease_token=?,
            lease_expires_at=?,updated_at=? WHERE id=?''', (token, time.time()+LEASE_SECONDS, now(), job_id))
        conn.execute("""UPDATE outbox_events SET status='published',published_at=?,
            lease_token=NULL,lease_expires_at=NULL WHERE job_id=? AND status IN ('pending','publishing')""",
            (now(), job_id))
        _event(conn, job_id, 'running', status='running', attempt=row['attempts']+1)
        return dict(conn.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone())


def heartbeat(job_id: str, token: str) -> bool:
    with transaction(immediate=True) as conn:
        result = conn.execute('''UPDATE jobs SET lease_expires_at=? WHERE id=? AND lease_token=?
            AND status IN ('running','cancelling')''', (time.time()+LEASE_SECONDS, job_id, token))
        return result.rowcount == 1


def progress(job_id: str, token: str, percent: int, stage: str, message: str | None = None) -> None:
    with transaction(immediate=True) as conn:
        result = conn.execute('''UPDATE jobs SET progress=?,stage=?,updated_at=?
            WHERE id=? AND lease_token=? AND status='running' ''', (percent, stage, now(), job_id, token))
        if result.rowcount:
            payload = {'status': 'running', 'progress': percent, 'stage': stage}
            if message:
                payload['message'] = message
            _event(conn, job_id, 'progress', **payload)


def _cancel_if_requested(conn, job_id: str, token: str) -> bool:
    row = conn.execute('SELECT status,lease_token FROM jobs WHERE id=?', (job_id,)).fetchone()
    if not row or row['lease_token'] != token:
        return True
    if row['status'] == 'cancelling':
        conn.execute("UPDATE jobs SET status='cancelled',stage='cancelled',lease_token=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?",
                     (now(), job_id))
        _event(conn, job_id, 'cancelled', status='cancelled')
        return True
    return row['status'] != 'running'


def complete(job_id: str, token: str, result: dict) -> bool:
    with transaction(immediate=True) as conn:
        if _cancel_if_requested(conn, job_id, token):
            return False
        row = conn.execute('SELECT document_version_id,kind FROM jobs WHERE id=?', (job_id,)).fetchone()
        if row['kind'] == 'parse':
            conn.execute('INSERT INTO parsed_documents VALUES(?,?,?,?,?,?)',
                         (new_id('parsed'), job_id, row['document_version_id'], result['parser_version'],
                          json.dumps(result, ensure_ascii=False), now()))
        conn.execute('''UPDATE jobs SET status='succeeded',stage='succeeded',progress=100,lease_token=NULL,
            lease_expires_at=NULL,error_code=NULL,error_message=NULL,retryable=0,updated_at=? WHERE id=?''', (now(), job_id))
        payload = {'status': 'succeeded', 'progress': 100}
        if row['kind'] != 'parse':
            payload['result'] = result
        _event(conn, job_id, 'succeeded', **payload)
        return True


def complete_asset_parse(
    job_id: str,
    token: str,
    *,
    asset_id: str,
    asset_version_id: str,
    parser_version: str,
    parse_method: str,
    result: dict,
    chunk_count: int,
    fields: list[dict],
    summary: dict,
) -> bool:
    """Atomically save a parsed asset attachment, refresh suggested fields and finish the job."""
    from bid_agent.repositories import asset_parsing

    with transaction(immediate=True) as conn:
        if _cancel_if_requested(conn, job_id, token):
            return False
        row = conn.execute('SELECT asset_version_id FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row or row['asset_version_id'] != asset_version_id:
            raise ConflictError('任务与资产附件版本不匹配')
        timestamp = now()
        asset_parsing.write_parse_in_conn(
            conn,
            asset_id=asset_id,
            asset_version_id=asset_version_id,
            job_id=job_id,
            parser_version=parser_version,
            parse_method=parse_method,
            result=result,
            chunk_count=chunk_count,
            fields=fields,
            timestamp=timestamp,
        )
        conn.execute('''UPDATE jobs SET status='succeeded',stage='succeeded',progress=100,lease_token=NULL,
            lease_expires_at=NULL,error_code=NULL,error_message=NULL,retryable=0,updated_at=? WHERE id=?''', (timestamp, job_id))
        _event(conn, job_id, 'succeeded', status='succeeded', progress=100, result=summary)
        return True


def fail(job_id: str, token: str, code: str, message: str, retryable: bool) -> None:
    with transaction(immediate=True) as conn:
        if _cancel_if_requested(conn, job_id, token):
            return
        row = conn.execute('SELECT attempts,max_attempts FROM jobs WHERE id=?', (job_id,)).fetchone()
        retry = retryable and row['attempts'] < row['max_attempts']
        status = 'retry_wait' if retry else 'failed'
        available_at = time.time() + min(120, 5 * 2**min(row['attempts'], 5)) if retry else 0
        # retryable column = an automatic retry is still scheduled; exhausted terminal failures set 0.
        can_retry = 1 if retry else 0
        conn.execute('''UPDATE jobs SET status=?,stage=?,error_code=?,error_message=?,retryable=?,
            available_at=?,lease_token=NULL,lease_expires_at=NULL,updated_at=? WHERE id=?''',
            (status, status, code, message[:1000], can_retry, available_at, now(), job_id))
        _event(conn, job_id, status, status=status, error_code=code, message=message[:1000], retryable=bool(retry))
        if retry:
            _enqueue(conn, job_id, available_at)


def recover_stale_jobs() -> int:
    """Recover lease-expired running/cancelling jobs from database state alone.

    Queued/retry_wait jobs are polled directly by ``claim_next_job``; workers do not rely on an
    external outbox relay, so recovery never re-inserts redundant outbox rows for healthy queued
    jobs. A read-only precheck avoids taking the PostgreSQL advisory write lock on idle ticks.
    """
    cutoff = time.time()
    with transaction() as conn:
        due = conn.execute(
            "SELECT 1 FROM jobs WHERE status IN ('running','cancelling') AND lease_expires_at<? LIMIT 1",
            (cutoff,),
        ).fetchone()
    if not due:
        return 0
    recovered = 0
    with transaction(immediate=True) as conn:
        for row in conn.execute("SELECT * FROM jobs WHERE status IN ('running','cancelling') AND lease_expires_at<?", (time.time(),)).fetchall():
            if row['status'] == 'cancelling':
                conn.execute("""UPDATE jobs SET status='cancelled',stage='cancelled',lease_token=NULL,
                    lease_expires_at=NULL,error_code=NULL,error_message=NULL,retryable=0,updated_at=? WHERE id=?""",
                    (now(), row['id']))
                conn.execute("UPDATE outbox_events SET status='cancelled' WHERE job_id=? AND status IN ('pending','publishing')",
                             (row['id'],))
                _event(conn, row['id'], 'cancelled', status='cancelled', reason='lease_expired_during_cancel')
                recovered += 1
                continue
            state = 'queued' if row['attempts'] < row['max_attempts'] else 'failed'
            message = '执行进程失去心跳，任务已恢复排队' if state == 'queued' else '执行进程失去心跳且已达最大尝试次数'
            conn.execute('''UPDATE jobs SET status=?,stage=?,lease_token=NULL,lease_expires_at=NULL,
                error_code='worker_lost',error_message=?,retryable=?,updated_at=? WHERE id=?''',
                (state, state, message, 1 if state == 'queued' else 0, now(), row['id']))
            if state == 'queued':
                _enqueue(conn, row['id'])
            _event(conn, row['id'], 'recovered', status=state, reason='worker_lost')
            recovered += 1
    return recovered


def claim_outbox() -> dict | None:
    with transaction(immediate=True) as conn:
        row = conn.execute('''SELECT o.* FROM outbox_events o JOIN jobs j ON j.id=o.job_id
            WHERE j.status IN ('queued','retry_wait') AND o.available_at<=?
            AND (o.status='pending' OR (o.status='publishing' AND o.lease_expires_at<?)) ORDER BY o.created_at LIMIT 1''',
            (time.time(), time.time())).fetchone()
        if not row:
            return None
        token = new_id('delivery')
        conn.execute("UPDATE outbox_events SET status='publishing',lease_token=?,lease_expires_at=?,attempts=attempts+1 WHERE id=?",
                     (token, time.time()+30, row['id']))
        return {**dict(row), 'lease_token': token}


def finish_delivery(event: dict, error: str | None = None) -> None:
    with transaction(immediate=True) as conn:
        if error:
            conn.execute('''UPDATE outbox_events SET status='pending',available_at=?,last_error=?,lease_token=NULL,
                lease_expires_at=NULL WHERE id=? AND lease_token=? AND status='publishing' ''',
                (time.time()+10, error[:500], event['id'], event['lease_token']))
        else:
            conn.execute('''UPDATE outbox_events SET status='published',published_at=?,last_error=NULL,
                lease_token=NULL,lease_expires_at=NULL WHERE id=? AND lease_token=? AND status='publishing' ''',
                (now(), event['id'], event['lease_token']))


def version_for_worker(version_id: str) -> dict:
    with transaction() as conn:
        row = conn.execute('SELECT * FROM document_versions WHERE id=?', (version_id,)).fetchone()
        if not row:
            raise NotFoundError('任务原件版本已不存在')
        return dict(row)
