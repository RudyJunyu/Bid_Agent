"""Shared runtime helpers for database-backed job handlers."""
import threading
from contextlib import contextmanager

from bid_agent.core.identity import Principal
from bid_agent.repositories import jobs
from bid_agent.repositories.platform import transaction


def principal(user_id: str) -> Principal:
    """Resolve job owner, refusing disabled accounts and fail-closed corrupt operator settings."""
    from bid_agent.services import operator_settings

    with transaction() as conn:
        row = conn.execute('SELECT id,username,is_admin FROM users WHERE id=?', (user_id,)).fetchone()
    if not row:
        raise ValueError('任务创建人不存在')
    if operator_settings.is_disabled(user_id):
        raise PermissionError(f'任务创建人 {row["username"]} 已被停用，拒绝执行后台任务')
    return Principal(row['id'], row['username'], bool(row['is_admin']))


@contextmanager
def heartbeat(job_id: str, lease_token: str):
    stopped = threading.Event()

    def beat():
        while not stopped.wait(15):
            try:
                if not jobs.heartbeat(job_id, lease_token):
                    return
            except Exception:
                # Never die with an unhandled thread traceback; the supervisor/parent enforces fencing.
                return

    thread = threading.Thread(target=beat, daemon=True, name=f'heartbeat-{job_id}')
    thread.start()
    try:
        yield
    finally:
        stopped.set()
        thread.join(timeout=1)
