"""Operator settings persisted to JSON, validated fail-closed.

Single-host installs store recovery targets, approval depth and disabled user IDs
in ``operator_settings.json``. If that file exists but is corrupt or has invalid
field types/values, ``load()`` raises ``OperatorSettingsError`` instead of silently
reviving disabled accounts or lowering ``approval_levels`` back to 1.
"""
from __future__ import annotations

import json
import os
import tempfile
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


class OperatorSettingsError(RuntimeError):
    """Raised when an existing operator settings file is unreadable or invalid."""


def settings_path() -> Path:
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'operator_settings.json')


def _corrupt(detail: str) -> OperatorSettingsError:
    return OperatorSettingsError(
        f'运维配置文件异常（{detail}），已按安全策略拒绝放行（防止停用账号被静默恢复或审批级别被静默下调）。'
        '请管理员检查并修复数据目录下的 operator_settings.json 后重试。'
    )


def _validate_levels(value, *, source: str) -> int:
    if isinstance(value, bool):
        raise _corrupt(f'approval_levels 非法：{source}')
    if isinstance(value, str) and value.strip() in {'1', '2'}:
        return int(value.strip())
    if isinstance(value, int) and value in (1, 2):
        return value
    raise _corrupt(f'approval_levels 必须为 1 或 2（当前 {source}）')


def _read_stored() -> dict | None:
    path = settings_path()
    if not path.is_file():
        return None
    try:
        stored = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _corrupt(f'读取或解析失败：{type(exc).__name__}') from exc
    if not isinstance(stored, dict):
        raise _corrupt('顶层必须是 JSON 对象')
    return stored


def load() -> dict:
    with _LOCK:
        stored = _read_stored()
        data = dict(DEFAULTS)
        data['disabled_user_ids'] = list(DEFAULTS['disabled_user_ids'])
        if stored is not None:
            if 'rpo_hours' in stored:
                data['rpo_hours'] = stored['rpo_hours']
            if 'rto_hours' in stored:
                data['rto_hours'] = stored['rto_hours']
            if 'approval_levels' in stored:
                data['approval_levels'] = _validate_levels(stored['approval_levels'], source='配置文件')
            if 'disabled_user_ids' in stored:
                ids = stored['disabled_user_ids']
                if not isinstance(ids, list) or any(not isinstance(item, str) for item in ids):
                    raise _corrupt('disabled_user_ids 必须是字符串数组')
                data['disabled_user_ids'] = [item for item in ids if item.strip()]
        data['rpo_hours'] = _choice(data['rpo_hours'], RPO_CHOICES, 24)
        data['rto_hours'] = _choice(data['rto_hours'], RTO_CHOICES, 2)
        data['approval_levels'] = _validate_levels(data['approval_levels'], source='归一化结果')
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
        raw_levels = patch.get('approval_levels', current['approval_levels'])
        if isinstance(raw_levels, bool):
            raise ValueError('approval_levels 必须为 1 或 2')
        try:
            levels_int = int(raw_levels)
        except (TypeError, ValueError) as exc:
            raise ValueError('approval_levels 必须为 1 或 2') from exc
        next_value = {
            'rpo_hours': _choice(patch.get('rpo_hours', current['rpo_hours']), RPO_CHOICES, current['rpo_hours']),
            'rto_hours': _choice(patch.get('rto_hours', current['rto_hours']), RTO_CHOICES, current['rto_hours']),
            'approval_levels': 2 if levels_int >= 2 else 1,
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
    # Standalone single-user mode has a single approver by design; authenticated
    # mode honors the configured approval depth (1 or 2) fail-closed.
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
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    tmp_name: str | None = None
    with _LOCK:
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=str(path.parent),
                prefix=f'.{path.name}.', suffix='.tmp', delete=False,
            ) as handle:
                tmp_name = handle.name
                handle.write(body)
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp_name, 0o600)
            except OSError:
                pass
            os.replace(tmp_name, path)
            tmp_name = None
        finally:
            if tmp_name and os.path.exists(tmp_name):
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
