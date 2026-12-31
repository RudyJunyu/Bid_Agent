"""Regressions for #9-A: jobs retry/lease recovery, worker watchdog/heartbeat, job runtime & read locks.

All users, projects and assets below are fictional presets (预设虚构数据).
"""
from __future__ import annotations

import io
import secrets
from datetime import date, timedelta

from docx import Document

from bid_agent.core.identity import Principal
from bid_agent.repositories import assets, jobs
from bid_agent.repositories.platform import transaction
from bid_agent.services import export_jobs, job_runtime, operator_settings, refine_jobs, scoring_requirements
from bid_agent.services.parse_jobs import is_transient_error


class _FakeUser:
    id = 'preset_worker_admin'
    username = 'preset_worker_admin'
    is_admin = True


USER = Principal(_FakeUser.id, _FakeUser.username, True)


def _ensure_user(user_id: str, username: str, is_admin: bool = True) -> Principal:
    with transaction() as conn:
        if not conn.execute('SELECT 1 FROM users WHERE id=? OR username=?', (user_id, username)).fetchone():
            conn.execute(
                'INSERT INTO users(id,username,password_hash,is_admin,created_at) VALUES(?,?,?,?,?)',
                (user_id, username, 'disabled', 1 if is_admin else 0, '2026-12-31T00:00:00+00:00'),
            )
    return Principal(user_id, username, is_admin)


def _docx_bytes(text: str) -> bytes:
    doc = Document()
    for line in text.splitlines():
        doc.add_paragraph(line)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _seed_version(client, text='预设招标文件：投标人须提供售后服务承诺函。'):
    _ensure_user(USER.id, USER.id, True)
    project = client.post('/v1/projects', json={'title': 'Worker回归-' + secrets.token_hex(4)})
    assert project.status_code == 201, project.text
    pid = project.json()['id']
    uploaded = client.post(
        f'/v1/projects/{pid}/documents',
        files={'file': ('preset.docx', _docx_bytes(text), 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')},
        data={'kind': 'tender'},
    )
    assert uploaded.status_code == 201, uploaded.text
    return pid, uploaded.json()['version']['id']


def test_fail_retryable_column_matches_auto_retry_state(client):
    _pid, version_id = _seed_version(client)
    j1, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    c1 = jobs.claim_job(j1['id'])
    with transaction(immediate=True) as conn:
        conn.execute('UPDATE jobs SET max_attempts=1 WHERE id=?', (j1['id'],))
    jobs.fail(j1['id'], c1['lease_token'], 'upstream_unavailable', 'HTTP 503 重试耗尽（预设）', True)
    after1 = jobs.get_job(j1['id'], USER)
    assert after1['status'] == 'failed'
    assert after1['retryable'] is False

    j2, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    c2 = jobs.claim_job(j2['id'])
    jobs.fail(j2['id'], c2['lease_token'], 'upstream_unavailable', 'HTTP 503 可重试（预设）', True)
    after2 = jobs.get_job(j2['id'], USER)
    assert after2['status'] == 'retry_wait'
    assert after2['retryable'] is True

    j3, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    c3 = jobs.claim_job(j3['id'])
    jobs.fail(j3['id'], c3['lease_token'], 'parse_failed', '格式损坏（预设）', False)
    after3 = jobs.get_job(j3['id'], USER)
    assert after3['status'] == 'failed'
    assert after3['retryable'] is False


def test_recover_stale_jobs_finishes_cancelling_and_idle_uses_no_write_lock(client, monkeypatch):
    _pid, version_id = _seed_version(client)
    job, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    jobs.cancel_job(job['id'], USER)
    assert jobs.get_job(job['id'], USER)['status'] == 'cancelling'
    with transaction(immediate=True) as conn:
        conn.execute('UPDATE jobs SET lease_expires_at=0 WHERE id=?', (job['id'],))
    assert jobs.recover_stale_jobs() >= 1
    recovered = jobs.get_job(job['id'], USER)
    assert recovered['status'] == 'cancelled'
    assert recovered['error_code'] is None
    assert recovered['error_message'] is None
    assert recovered['retryable'] is False

    immediate_flags = []
    real_tx = jobs.transaction

    def spy_tx(*args, **kwargs):
        immediate_flags.append(bool(kwargs.get('immediate')))
        return real_tx(*args, **kwargs)

    monkeypatch.setattr(jobs, 'transaction', spy_tx)
    assert jobs.recover_stale_jobs() == 0
    assert immediate_flags == [False], f'idle recovery should only do read-only precheck, got {immediate_flags}'


def test_claim_job_marks_audit_outbox_published(client):
    _pid, version_id = _seed_version(client)
    job, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None
    with transaction() as conn:
        statuses = [r[0] for r in conn.execute('SELECT status FROM outbox_events WHERE job_id=?', (job['id'],)).fetchall()]
    assert statuses and all(s == 'published' for s in statuses)


class _ExitCalled(BaseException):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _run_watch(script):
    """Simulate worker._watch_loop with an os._exit stand-in that never returns (like real os._exit)."""
    from bid_agent import worker

    now = [0.0]
    items = list(script)
    stats = {"lookups": 0, "exit_code": None}

    def clock():
        return now[0]

    def sleep(seconds):
        now[0] += seconds

    def lookup(*_args):
        item = items.pop(0)
        if item == "__past_deadline__":
            stats["lookups"] += 1
            now[0] = worker.HARD_TIMEOUT_SECONDS + 99999.0
            return {"status": "running"}
        stats["lookups"] += 1
        if isinstance(item, Exception):
            raise item
        return item

    def exit_fn(code):
        stats["exit_code"] = code
        raise _ExitCalled(code)

    try:
        worker._watch_loop("j", "t", clock=clock, sleep=sleep, exit_fn=exit_fn, owned_lookup=lookup)
    except _ExitCalled:
        pass
    return stats


def test_watch_loop_survives_brief_db_errors_until_hard_deadline():
    # Two consecutive DB errors followed by healthy 'running' must NOT trigger exit;
    # loop only exits when the hard deadline is finally reached after recovery.
    stats = _run_watch([
        RuntimeError("locked 1"), TimeoutError("timeout 2"), {"status": "running"}, "__past_deadline__",
    ])
    assert stats == {"lookups": 4, "exit_code": 1}


def test_watch_loop_exits_on_third_consecutive_error():
    stats = _run_watch([RuntimeError("1"), RuntimeError("2"), TimeoutError("3"), {"status": "running"}])
    assert stats == {"lookups": 3, "exit_code": 1}


def test_watch_loop_exits_immediately_on_lease_or_running_loss():
    assert _run_watch([{"status": "cancelled"}, "__past_deadline__"]) == {"lookups": 1, "exit_code": 1}
    assert _run_watch([None, "__past_deadline__"]) == {"lookups": 1, "exit_code": 1}


def test_worker_heartbeat_loss_recovers_and_heartbeat_paths(monkeypatch, tmp_path):
    from bid_agent import worker

    class Proc:
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            self.returncode = -15

        def kill(self):
            self.returncode = -9

        def wait(self, timeout=None):
            return self.returncode

    job = {'id': 'preset-hb-job', 'lease_token': 'lease-hb', 'status': 'running'}
    failed = []
    pending = [job]
    now = [0.0]
    proc = Proc()
    monkeypatch.setattr(worker.jobs, 'recover_stale_jobs', lambda: 0)
    monkeypatch.setattr(worker.jobs, 'claim_next_job', lambda: pending.pop(0) if pending else None)
    monkeypatch.setattr(worker.jobs, 'owned_job', lambda *_: job)
    monkeypatch.setattr(worker.jobs, 'heartbeat', lambda *_: False)
    monkeypatch.setattr(worker.jobs, 'fail', lambda *args: failed.append(args))

    sup = worker.Worker(spawn=lambda _: proc, clock=lambda: now[0], timeout=2000, heartbeat_path=tmp_path / 'hb')
    sup.tick()
    now[0] = 16
    sup.tick()
    assert proc.terminate is not None and proc.returncode is not None
    assert failed and failed[0][2] == 'heartbeat_lost'
    assert sup.active is None

    monkeypatch.delenv('BID_WORKER_HEARTBEAT_PATH', raising=False)
    assert worker.default_heartbeat_path().name == f'worker-heartbeat-{__import__("os").getpid()}'
    monkeypatch.setenv('BID_WORKER_HEARTBEAT_PATH', str(tmp_path / 'custom-hb'))
    assert worker.default_heartbeat_path() == tmp_path / 'custom-hb'


def test_transient_error_classification():
    class StatusExc(Exception):
        def __init__(self, status_code, msg):
            super().__init__(msg)
            self.status_code = status_code

    assert is_transient_error(StatusExc(503, 'Service Unavailable')) is True
    assert is_transient_error(StatusExc(429, 'Too Many Requests')) is True
    assert is_transient_error(StatusExc(401, 'Invalid API key')) is False
    assert is_transient_error(StatusExc(403, 'Forbidden')) is False
    assert is_transient_error(TimeoutError('timed out')) is True
    assert is_transient_error(ValueError('invalid template')) is False
    assert is_transient_error(PermissionError('user disabled')) is False


def test_disabled_owner_blocks_principal_and_fails_jobs_without_running_body(client, monkeypatch, tmp_path):
    pid, version_id = _seed_version(client)
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    operator_settings.set_user_disabled(USER.id, True)
    try:
        assert operator_settings.is_disabled(USER.id) is True
        try:
            job_runtime.principal(USER.id)
        except PermissionError:
            pass
        else:
            raise AssertionError('disabled job owner must be rejected by principal()')

        exp_job, _ = jobs.create_project_job(pid, version_id, 'export', {}, secrets.token_hex(8), USER)
        claimed_e = jobs.claim_job(exp_job['id'])
        assert claimed_e is not None
        monkeypatch.setattr(
            export_jobs.bid_export, 'export_docx',
            lambda *_a, **_k: (_ for _ in ()).throw(AssertionError('export_docx must NOT run for disabled owner')),
        )
        assert export_jobs.execute_job(exp_job['id'], claimed_e['lease_token']) is False
        exp_after = jobs.get_job(exp_job['id'], USER)
        assert exp_after['status'] == 'failed'
        assert exp_after['retryable'] is False
        assert '停用' in (exp_after['error_message'] or '')

        ref_job, _ = jobs.create_project_job(
            pid, version_id, 'requirement_refine', {'parse_job_id': version_id}, secrets.token_hex(8), USER,
        )
        claimed_r = jobs.claim_job(ref_job['id'])
        assert claimed_r is not None
        assert refine_jobs.execute_job(ref_job['id'], claimed_r['lease_token']) is False
        ref_after = jobs.get_job(ref_job['id'], USER)
        assert ref_after['status'] == 'failed'
        assert ref_after['retryable'] is False
        assert '停用' in (ref_after['error_message'] or '')
    finally:
        operator_settings.set_user_disabled(USER.id, False)


def test_export_job_failure_persists_real_reason(client, monkeypatch):
    pid, version_id = _seed_version(client)

    job, _ = jobs.create_project_job(
        pid, version_id, 'export',
        {'bid_version_id': 'b-preset', 'template_id': None, 'force_skip_gate': False,
         'notes': '', 'bidder_name': None, 'convert_pdf': False},
        secrets.token_hex(8), USER,
    )
    claimed = jobs.claim_job(job['id'])
    assert claimed is not None

    def reject_export(*_a, **_k):
        raise ValueError('审查闸门未通过：存在 1 项未闭环高风险（预设）')

    monkeypatch.setattr(export_jobs.bid_export, 'export_docx', reject_export)
    assert export_jobs.execute_job(job['id'], claimed['lease_token']) is False
    failed = jobs.get_job(job['id'], USER)
    assert failed['status'] == 'failed'
    assert failed['error_code'] == 'export_failed'
    assert '审查闸门未通过' in failed['error_message']
    assert failed['retryable'] is False

    job2, _ = jobs.create_project_job(
        pid, version_id, 'export',
        {'bid_version_id': 'b-preset', 'template_id': None, 'force_skip_gate': False,
         'notes': '', 'bidder_name': None, 'convert_pdf': False},
        secrets.token_hex(8), USER,
    )
    claimed2 = jobs.claim_job(job2['id'])
    monkeypatch.setattr(export_jobs.bid_export, 'export_docx', lambda *_a, **_k: (_ for _ in ()).throw(TimeoutError('LibreOffice timed out')))
    assert export_jobs.execute_job(job2['id'], claimed2['lease_token']) is False
    retrying = jobs.get_job(job2['id'], USER)
    assert retrying['status'] == 'retry_wait'
    assert retrying['retryable'] is True


def test_asset_read_only_avoids_write_tx_and_still_refreshes_expired(client, monkeypatch):
    _pid, _vid = _seed_version(client)
    yesterday = (date.today() - timedelta(days=2)).isoformat()
    created = client.post('/v1/enterprise-assets', json={
        'category': 'qualification', 'title': '预设即将过期证书', 'subject_name': '预设示例企业',
        'expires_on': '2099-01-01', 'status': 'active',
    })
    assert created.status_code == 201, created.text
    asset_id = created.json()['id']
    # Force an artificial stale row whose expires_on is past while validity_status is still 'valid'.
    with transaction(immediate=True) as conn:
        conn.execute(
            "UPDATE enterprise_assets SET expires_on=?, validity_status='valid', status='active', review_status='approved' WHERE id=?",
            (yesterday, asset_id),
        )

    immediate_calls = []
    real_tx = assets.transaction

    def spy_tx(*args, **kwargs):
        immediate_calls.append(bool(kwargs.get('immediate')))
        return real_tx(*args, **kwargs)

    monkeypatch.setattr(assets, 'transaction', spy_tx)
    got = assets.get_asset(asset_id, USER)
    assert got['validity_status'] == 'expired'
    assert immediate_calls.count(True) == 1, f'expected exactly one short refresh write txn, got {immediate_calls}'

    immediate_calls.clear()
    listed = assets.list_assets(USER)
    assert isinstance(listed, list)
    assert True not in immediate_calls, f'fresh read-only list_assets must not open write transaction: {immediate_calls}'


def test_scoring_load_parsed_blocks_uses_latest_succeeded_parse(client):
    _pid, version_id = _seed_version(client)
    j1, _ = jobs.create_job(version_id, {}, secrets.token_hex(8), USER)
    c1 = jobs.claim_job(j1['id'])
    blocks = [{'type': 'paragraph', 'text': '预设最新成功解析块'}]
    assert jobs.complete(j1['id'], c1['lease_token'], {'parser_version': 'test', 'blocks': blocks, 'sections': []})

    # A newer failed parse job must not mask the latest succeeded parse result.
    j2, _ = jobs.create_job(version_id, {'parse_method': 'docx2python'}, secrets.token_hex(8), USER)
    c2 = jobs.claim_job(j2['id'])
    jobs.fail(j2['id'], c2['lease_token'], 'parse_failed', '预设新解析失败', False)

    loaded = scoring_requirements.load_parsed_blocks(version_id, USER)
    assert loaded == blocks
