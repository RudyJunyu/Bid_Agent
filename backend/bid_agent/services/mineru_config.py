"""MinerU integration status: read/mask/test; persisted override without writing .env."""
from __future__ import annotations

import json
import os
import tempfile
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
    tmp_name: str | None = None
    with _LOCK:
        try:
            with tempfile.NamedTemporaryFile(
                mode='w', encoding='utf-8', dir=str(path.parent),
                prefix=f'.{path.name}.', suffix='.tmp', delete=False,
            ) as handle:
                tmp_name = handle.name
                json.dump(values, handle, ensure_ascii=False, indent=2)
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
    """Read-only token check that never creates tasks or consumes parse quota.

    MinerU exposes no standalone health endpoint: GET /extract/task/<id> on a
    non-existent probe id returns HTTP 200 with body ``code=-60012`` ("task not
    found"), whereas invalid tokens return HTTP 401 (``msgCode=A0202``). Only
    status_code==200 used to pass, surfacing a confusing raw "task not found"
    body as success and ignoring business error envelopes. Distinguish explicit
    auth failures (401/403, msgCode A02xx) and non-JSON/other business errors from
    the authenticated not-found response.
    """
    token = _token()
    if not token:
        return {'ok': False, 'detail': '未配置 MINERU_API_TOKEN'}
    try:
        response = requests.get(
            'https://mineru.net/api/v4/extract/task/preset_connection_probe_nonexistent',
            headers={'Authorization': f'Bearer {token}'},
            timeout=min(30, _timeout()),
        )
    except requests.RequestException as exc:
        return {'ok': False, 'detail': str(exc)[:200]}
    status = getattr(response, 'status_code', 0)
    if status in (401, 403):
        return {'ok': False, 'status_code': status, 'detail': 'MinerU 鉴权失败（令牌无效、过期或无权限）'}
    if status != 200:
        return {'ok': False, 'status_code': status, 'detail': f'MinerU 连接失败（HTTP {status}）'}
    try:
        payload = response.json()
    except (ValueError, AttributeError):
        return {'ok': False, 'status_code': status, 'detail': 'MinerU 返回了非 JSON 响应，无法确认鉴权状态'}
    if not isinstance(payload, dict):
        return {'ok': False, 'status_code': status, 'detail': 'MinerU 返回了非预期 JSON 结构'}
    code = payload.get('code')
    msg_code = str(payload.get('msgCode') or '').upper()
    msg = str(payload.get('msg') or '').lower()
    if msg_code in {'A0201', 'A0202', 'A0203'} or code in (401, 403):
        return {'ok': False, 'status_code': status, 'detail': 'MinerU 鉴权失败（响应未通过认证）'}
    if code == 0 or code == -60012 or (isinstance(code, int) and code < 0 and 'task not found' in msg):
        return {
            'ok': True,
            'status_code': status,
            'detail': '连接与鉴权成功（只读查询确认令牌有效，未创建任务、未消耗解析额度）',
        }
    return {'ok': False, 'status_code': status, 'detail': f'MinerU 返回异常响应（code={code}）'}
