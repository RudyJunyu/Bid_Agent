"""Worker supervisor lifecycle contracts without starting a real parser."""
import pytest


class Clock:
    def __init__(self, now=0):
        self.now = now

    def __call__(self):
        return self.now


class FakeProcess:
    def __init__(self, alive=True):
        self.returncode = None if alive else 0
        self.terminated = False

    def poll(self):
        return self.returncode

    def wait(self, timeout=None):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def kill(self):
        self.returncode = -9


def _job(**overrides):
    job = {'id': 'job-1', 'lease_token': 'lease-1', 'status': 'running', 'document_version_id': 'ver-1'}
    job.update(overrides)
    return job


@pytest.fixture
def build(monkeypatch, tmp_path):
    from bid_agent import worker

    def make(*, owned=None, job=None, proc=None, fail_log=None, timeout=20, heartbeat=None, claims=None):
        job = job or _job()
        proc = proc or FakeProcess()
        clock = Clock()
        # One due attempt by default: after the first claim the queue looks empty.
        pending = iter(claims if claims is not None else [job, None])
        monkeypatch.setattr(worker.jobs, 'recover_stale_jobs', lambda: 0)
        monkeypatch.setattr(worker.jobs, 'owned_job', owned or (lambda *_: job))
        monkeypatch.setattr(worker.jobs, 'heartbeat', heartbeat or (lambda *_: True))
        monkeypatch.setattr(worker.jobs, 'claim_next_job', lambda: next(pending, None))
        monkeypatch.setattr(worker.jobs, 'fail', lambda *args: (fail_log if fail_log is not None else []).append(args))
        supervisor = worker.Worker(spawn=lambda _: proc, clock=clock, timeout=timeout,
                                   heartbeat_path=tmp_path / 'heartbeat')
        return supervisor, job, proc, clock

    return make, worker, tmp_path


def test_worker_claims_the_next_due_attempt_and_touches_its_heartbeat(build):
    make, worker, tmp_path = build
    supervisor, job, proc, _ = make()

    supervisor.tick()

    assert supervisor.active == (job, proc)
    assert (tmp_path / 'heartbeat').exists()


def test_worker_heartbeats_the_lease_while_the_attempt_runs(build):
    make, worker, tmp_path = build
    beats = []
    supervisor, _, _, clock = make(heartbeat=lambda *_: beats.append(1) or True)

    supervisor.tick()
    clock.now = 16
    supervisor.tick()

    assert beats == [1]


def test_worker_hard_timeout_terminates_the_attempt_and_retries(build):
    make, worker, tmp_path = build
    failed = []
    supervisor, _, proc, clock = make(fail_log=failed, timeout=2)

    supervisor.tick()
    clock.now = 3
    supervisor.tick()

    assert failed and failed[0][2] == 'hard_timeout'
    assert proc.terminated is True
    assert supervisor.active is None


def test_worker_cancel_stops_the_running_attempt_before_marking_it(build):
    make, worker, tmp_path = build
    failed = []
    job = _job()
    supervisor, _, proc, clock = make(fail_log=failed, job=job,
                                      owned=lambda *_: dict(job, status='cancelling'))

    supervisor.tick()
    clock.now = 1
    supervisor.tick()

    assert failed and failed[0][2] == 'cancelled'
    assert proc.terminated is True


def test_worker_reports_an_attempt_that_exits_without_a_terminal_state(build):
    make, worker, tmp_path = build
    failed = []
    supervisor, _, _, clock = make(fail_log=failed, proc=FakeProcess(alive=False))

    supervisor.tick()
    clock.now = 1
    supervisor.tick()

    assert failed and failed[0][2] == 'worker_lost'


def test_worker_releases_the_lease_when_it_loses_ownership(build):
    make, worker, tmp_path = build
    supervisor, _, proc, clock = make(owned=lambda *_: None)

    supervisor.tick()
    clock.now = 1
    supervisor.tick()

    assert proc.terminated is True
    assert supervisor.active is None


def test_worker_shutdown_releases_the_attempt_for_retry(build):
    make, worker, tmp_path = build
    failed = []
    supervisor, _, proc, _ = make(fail_log=failed)

    supervisor.tick()
    supervisor.close()

    assert failed and failed[0][2] == 'worker_shutdown'
    assert proc.terminated is True
    assert not (tmp_path / 'heartbeat').exists()