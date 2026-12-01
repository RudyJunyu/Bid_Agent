"""MinerU integration status: read/mask/test; runtime override without writing .env."""
from __future__ import annotations

import json
import os
import threading
from typing import Any

import requests

from bid_agent.core.settings import STORAGE_DIR

_LOCK = threading.RLock()
_runtime_overrides: dict[str, str] = {}
_OVERRIDE = None


def _path():
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'mineru_override.json')


def _stored() -> dict[str, str]:
    path = _path()
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(payload, dict):
        return {}
    return {key: str(value) for key, value in payload.items() if value is not None}


def _persist(values: dict[str, str]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(values, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)


def _token() -> str:
    stored = _stored()
    return (_runtime_overrides.get('token') or stored.get('token') or os.getenv('MINERU_API_TOKEN') or '').strip()


def _timeout() -> int:
    stored = _stored()
    raw = _runtime_overrides.get('timeout') or stored.get('timeout') or os.getenv('MINERU_REQUEST_TIMEOUT') or '120'
    try:
        return int(raw)
    except ValueError:
        return 120


def get_public_config() -> dict[str, Any]:
    token = _token()
    masked = ''
    if token:
        masked = token[:4] + '…' + token[-4:] if len(token) > 8 else '****'
    return {
        'configured': bool(token),
        'token_masked': masked,
        'timeout': _timeout(),
        'base_url': 'https://mineru.net/api/v4',
        'runtime_override': bool(_runtime_overrides or _stored()),
        'note': '密钥请写在部署环境的 .env。页面覆盖写入数据目录，API 与 Worker 共用；清除后恢复环境变量。',
    }


def set_runtime_override(*, token: str | None = None, timeout: int | None = None) -> dict[str, Any]:
    with _LOCK:
        stored = _stored()
        if token is not None:
            cleaned = token.strip()
            if cleaned:
                _runtime_overrides['token'] = cleaned
                stored['token'] = cleaned
            else:
                _runtime_overrides.pop('token', None)
                stored.pop('token', None)
        if timeout is not None:
            value = str(int(timeout))
            _runtime_overrides['timeout'] = value
            stored['timeout'] = value
        _persist(stored)
    return get_public_config()


def clear_runtime_override() -> dict[str, Any]:
    with _LOCK:
        _runtime_overrides.clear()
        path = _path()
        if path.is_file():
            path.unlink()
    return get_public_config()


def test_connection() -> dict[str, Any]:
    token = _token()
    if not token:
        return {'ok': False, 'detail': '未配置 MINERU_API_TOKEN'}
    try:
        response = requests.get(
            'https://mineru.net/api/v4/extract/task/healthcheck',
            headers={'Authorization': f'Bearer {token}'},
            timeout=min(30, _timeout()),
        )
        return {
            'ok': response.status_code == 200,
            'status_code': response.status_code,
            'detail': (response.text or '')[:300],
        }
    except requests.RequestException as exc:
        return {'ok': False, 'detail': str(exc)}
