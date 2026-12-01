"""Operator choices for a personal or single-host install. No production sign-off workflow."""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path

from bid_agent.core.settings import DATABASE_URL, STORAGE_DIR

_LOCK = threading.RLock()
_OVERRIDE: Path | None = None
RPO_CHOICES = (1, 6, 12, 24, 48, 72)
RTO_CHOICES = (1, 2, 4, 8, 24)
DEFAULTS = {
    'rpo_hours': 24,
    'rto_hours': 2,
    'approval_levels': 1,
    'disabled_user_ids': [],
}


def settings_path() -> Path:
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'operator_settings.json')


def load() -> dict:
    path = settings_path()
    data = dict(DEFAULTS)
    if path.is_file():
        try:
            stored = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, json.JSONDecodeError):
            stored = {}
        if isinstance(stored, dict):
            data.update({key: stored.get(key, data[key]) for key in DEFAULTS})
    data['rpo_hours'] = _choice(data['rpo_hours'], RPO_CHOICES, 24)
    data['rto_hours'] = _choice(data['rto_hours'], RTO_CHOICES, 2)
    data['approval_levels'] = 2 if int(data['approval_levels'] or 1) >= 2 else 1
    data['disabled_user_ids'] = [str(item) for item in data['disabled_user_ids'] if str(item).strip()]
    data['database'] = 'postgresql' if DATABASE_URL else 'sqlite'
    data['cutover'] = 'already_postgresql' if DATABASE_URL else 'sqlite_local'
    data['cutover_note'] = (
        '当前库已是 PostgreSQL，没有另一套待切换的生产库。'
        if DATABASE_URL else
        '当前是本机 SQLite。若以后要换到 PostgreSQL，使用文档中的离线迁移，而不是在这台空库上做切流。'
    )
    data['object_store'] = os.getenv('BID_OBJECT_STORE', 'local').strip() or 'local'
    return data


def update(patch: dict) -> dict:
    with _LOCK:
        current = load()
        next_value = {
            'rpo_hours': _choice(patch.get('rpo_hours', current['rpo_hours']), RPO_CHOICES, current['rpo_hours']),
            'rto_hours': _choice(patch.get('rto_hours', current['rto_hours']), RTO_CHOICES, current['rto_hours']),
            'approval_levels': 2 if int(patch.get('approval_levels', current['approval_levels']) or 1) >= 2 else 1,
            'disabled_user_ids': list(current['disabled_user_ids']),
        }
        _write(next_value)
        return load()


def set_user_disabled(user_id: str, disabled: bool) -> dict:
    with _LOCK:
        current = load()
        ids = [item for item in current['disabled_user_ids'] if item != user_id]
        if disabled:
            ids.append(user_id)
        _write({
            'rpo_hours': current['rpo_hours'],
            'rto_hours': current['rto_hours'],
            'approval_levels': current['approval_levels'],
            'disabled_user_ids': ids,
        })
        return load()


def is_disabled(user_id: str) -> bool:
    return user_id in set(load()['disabled_user_ids'])


def approval_levels() -> int:
    if os.getenv('BID_AUTH_ENABLED', '').strip().lower() not in {'1', 'true', 'yes', 'on'}:
        return 1
    return int(load()['approval_levels'])


def _choice(value, choices: tuple[int, ...], fallback: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return fallback
    return number if number in choices else fallback


def _write(payload: dict) -> None:
    path = settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    with _LOCK:
        temporary.write_text(body, encoding='utf-8')
        temporary.replace(path)
