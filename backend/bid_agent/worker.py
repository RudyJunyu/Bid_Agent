"""Run with python -m bid_agent.worker; each attempt runs in a fresh process."""
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from bid_agent.repositories import jobs

logger = logging.getLogger(__name__)
HARD_TIMEOUT_SECONDS = 2000


def default_heartbeat_path() -> Path:
    """Per-process supervisor heartbeat file so multiple workers never unlink each other."""
    configured = os.getenv('BID_WORKER_HEARTBEAT_PATH', '').strip()
    if configured:
        return Path(configured)
    return Path(tempfile.gettempdir()) / f'worker-heartbeat-{os.getpid()}'


HEARTBEAT_PATH = default_heartbeat_path()


def spawn_attempt(job):
    return subprocess.Popen([sys.executable, '-m', 'bid_agent.worker', '--attempt',
                             job['id'], job['lease_token']], stdin=subprocess.DEVNULL)


def stop_process(process):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class Worker:
    def __init__(self, *, spawn=spawn_attempt, clock=time.monotonic, timeout=HARD_TIMEOUT_SECONDS,
                 heartbeat_path=None):
        self.spawn, self.clock, self.timeout = spawn, clock, timeout
        self.heartbeat_path = Path(heartbeat_path) if heartbeat_path is not None else default_heartbeat_path()
        self.active = None
        self.deadline = 0
        self.next_heartbeat = 0

    def finish(self, code, message):
        job, process = self.active
        stop_process(process)  # Never relinquish an attempt while its process is still alive.
        jobs.fail(job['id'], job['lease_token'], code, message, True)
        self.active = None

    def tick(self):
        current = self.clock()
        if self.active:
            job, process = self.active
            if current >= self.deadline:
                self.finish('hard_timeout', f'解析进程超过 {int(self.timeout)} 秒硬超时限制')
            else:
                owned = jobs.owned_job(job['id'], job['lease_token'])
                if not owned:
                    stop_process(process)
                    self.active = None
                elif owned['status'] == 'cancelling':
                    self.finish('cancelled', '解析已取消')
                elif process.poll() is not None:
                    self.finish('worker_lost', '解析进程退出但未提交终态')
                elif current >= self.next_heartbeat:
                    if not jobs.heartbeat(job['id'], job['lease_token']):
                        stop_process(process)
                        # If lease is still owned (clock/DB hiccup rather than reclaimer), fail attempt now.
                        if jobs.owned_job(job['id'], job['lease_token']):
                            jobs.fail(job['id'], job['lease_token'], 'heartbeat_lost',
                                      '租约心跳续期失败，已终止当前尝试', True)
                        self.active = None
                    self.next_heartbeat = current + 15
        jobs.recover_stale_jobs()
        if not self.active:
            job = jobs.claim_next_job()
            if job:
                try:
                    process = self.spawn(job)
                except Exception:
                    jobs.fail(job['id'], job['lease_token'], 'worker_start_failed', '无法启动解析进程', True)
                    raise
                self.active = (job, process)
                self.deadline = self.clock() + self.timeout
                self.next_heartbeat = self.clock() + 15
        # Only a successful DB/supervisor iteration is healthy, even while parsing.
        self.heartbeat_path.touch()

    def close(self):
        try:
            if self.active:
                self.finish('worker_shutdown', '解析进程随 Worker 停止，可重试')
        finally:
            self.heartbeat_path.unlink(missing_ok=True)


def _watch_loop(job_id, token, *, max_failures=3, clock=time.monotonic, sleep=time.sleep,
                exit_fn=os._exit, owned_lookup=None):
    """Orphan/lease watchdog tolerating brief transient DB hiccups (default 3 consecutive failures)."""
    lookup = owned_lookup or jobs.owned_job
    deadline = clock() + HARD_TIMEOUT_SECONDS
    failures = 0
    while clock() < deadline:
        sleep(15)
        try:
            owned = lookup(job_id, token)
        except Exception as exc:  # noqa: BLE001 - tolerate brief DB outages / lock timeouts
            failures += 1
            logger.warning('Attempt watchdog ownership lookup failed (%s/%s): %s',
                           failures, max_failures, type(exc).__name__)
            if failures >= max_failures:
                exit_fn(1)
                return
            continue
        failures = 0
        if not owned or owned.get('status') != 'running':
            exit_fn(1)
            return
    exit_fn(1)


def run_attempt(job_id, token):
    # Independent watchdog: an orphaned child cannot run forever after parent death.
    threading.Thread(target=_watch_loop, args=(job_id, token), daemon=True).start()
    from bid_agent.services.parse_jobs import execute_parse_job

    owned = jobs.owned_job(job_id, token)
    if not owned:
        return
    kind = owned.get('kind', 'parse')
    if kind == 'parse':
        execute_parse_job(job_id, lease_token=token)
    elif kind == 'requirement_refine':
        from bid_agent.services.refine_jobs import execute_job
        execute_job(job_id, lease_token=token)
    elif kind == 'export':
        from bid_agent.services.export_jobs import execute_job
        execute_job(job_id, lease_token=token)
    elif kind == 'section_generation':
        from bid_agent.services.section_jobs import execute_job
        execute_job(job_id, lease_token=token)
    elif kind == 'asset_parse':
        from bid_agent.services.asset_parse_jobs import execute_job
        execute_job(job_id, lease_token=token)
    else:
        raise ValueError(f'未知任务类型：{kind}')


def main():
    logging.basicConfig(level=logging.INFO)
    if len(sys.argv) == 4 and sys.argv[1] == '--attempt':
        run_attempt(sys.argv[2], sys.argv[3])
        return
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    worker = Worker()
    try:
        while not stopped.is_set():
            try:
                worker.tick()
            except Exception:
                logger.exception('Worker iteration failed')
            stopped.wait(1)
    finally:
        worker.close()


if __name__ == '__main__':
    main()
