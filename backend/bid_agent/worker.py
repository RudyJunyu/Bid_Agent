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
HEARTBEAT_PATH = Path(tempfile.gettempdir()) / 'worker-heartbeat'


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
                 heartbeat_path=HEARTBEAT_PATH):
        self.spawn, self.clock, self.timeout = spawn, clock, timeout
        self.heartbeat_path = heartbeat_path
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


def run_attempt(job_id, token):
    # Independent watchdog: an orphaned child cannot run forever after parent death.
    def watch():
        deadline = time.monotonic() + HARD_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            time.sleep(15)
            try:
                owned = jobs.owned_job(job_id, token)
                if not owned or owned['status'] != 'running':
                    os._exit(1)
            except Exception:
                os._exit(1)
        os._exit(1)

    threading.Thread(target=watch, daemon=True).start()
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
