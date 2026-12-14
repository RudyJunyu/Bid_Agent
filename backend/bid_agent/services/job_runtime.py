"""Shared runtime helpers for database-backed job handlers."""
import threading
from contextlib import contextmanager

from bid_agent.core.identity import Principal
from bid_agent.repositories import jobs
from bid_agent.repositories.platform import transaction


def principal(user_id: str) -> Principal:
    with transaction() as conn:
        row = conn.execute('SELECT id,username,is_admin FROM users WHERE id=?', (user_id,)).fetchone()
    if not row:
        raise ValueError('任务创建人不存在')
    return Principal(row['id'], row['username'], bool(row['is_admin']))


@contextmanager
def heartbeat(job_id: str, lease_token: str):
    stopped = threading.Event()

    def beat():
        while not stopped.wait(15):
            if not jobs.heartbeat(job_id, lease_token):
                return

    thread = threading.Thread(target=beat, daemon=True, name=f'heartbeat-{job_id}')
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=1)
