#!/usr/bin/env python3
"""HTTP smoke check through Nginx; no model credentials or paid API calls.

- Always checks static entry pages, gateway ``/healthz`` and backend
  ``/api/health`` / ``/api/ready`` without credentials.
- Queries ``/api/auth/status``:
  - auth disabled: also verifies ``/api/projects`` and ``/api/knowledge/entries``.
  - auth enabled: first verifies unauthenticated ``/api/projects`` is rejected
    (401/403), then logs in when admin credentials are supplied via
    ``--username`` / ``--password`` or environment variables
    ``BID_SMOKE_USERNAME`` / ``BID_SMOKE_PASSWORD`` (falling back to
    ``BID_ADMIN_USERNAME`` / ``BID_ADMIN_PASSWORD``). Legacy knowledge routes are
    admin-only by design, so non-admin accounts verify 403 there.
- Passwords, session cookies and CSRF tokens are never printed.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from typing import Any, Callable

# (status_code, response_headers_lower_key_list, body_bytes) with headers flattened as (name, value)
FetchFn = Callable[[str, str, dict[str, str], bytes | None, float], tuple[int, list[tuple[str, str]], bytes]]


def _urllib_fetch(method: str, url: str, headers: dict[str, str], data: bytes | None, timeout: float):
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, list(response.headers.items()), response.read()
    except urllib.error.HTTPError as exc:
        body = exc.read()
        return exc.code, list(exc.headers.items()), body


def _extract_cookie(header_items: list[tuple[str, str]], name: str) -> str:
    for key, value in header_items:
        if key.lower() == 'set-cookie':
            for part in str(value).split(','):
                part = part.strip()
                if part.startswith(f'{name}='):
                    token = part.split(';', 1)[0][len(name) + 1:]
                    if token:
                        return token
    match = None
    for key, value in header_items:
        if key.lower() == 'set-cookie' and not match:
            match = re.search(rf'(?:^|[;,\s]){re.escape(name)}=([^;,\s]+)', str(value))
    return match.group(1) if match else ''


def _json_body(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw.decode('utf-8'))
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def run_checks(
    base_url: str,
    *,
    username: str = '',
    password: str = '',
    timeout: float = 15.0,
    require_auth: bool = False,
    fetch: FetchFn | None = None,
    log: Callable[[str], None] = print,
) -> int:
    base = base_url.rstrip('/')
    raw_fetch = fetch or _urllib_fetch

    def call(method: str, path: str, body: dict | None = None, auth_headers: dict[str, str] | None = None):
        headers = dict(auth_headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        status, items, raw = raw_fetch(method, base + path, headers, data, timeout)
        return status, items, raw, _json_body(raw)

    def expect_json(path: str, key: str, auth_headers: dict[str, str] | None = None):
        status, _items, _raw, data = call('GET', path, auth_headers=auth_headers)
        assert status == 200, f'{path} HTTP {status}'
        assert key in data, f'{path} missing key {key!r}'
        log(f'PASS {path}')

    for path in ('/app.js', '/styles.css', '/healthz'):
        status, _items, _raw, _data = call('GET', path)
        assert status == 200, f'{path} HTTP {status}'
        log(f'PASS {path}')

    status, _items, raw, _data = call('GET', '/')
    assert status == 200, f'/ HTTP {status}'
    assert b'./workspace.js' in raw, '/ missing ./workspace.js entry script'
    log('PASS / (workspace entry)')

    expect_json('/api/health', 'status')
    expect_json('/api/ready', 'status')

    status, _items, _raw, auth_status = call('GET', '/api/auth/status')
    assert status == 200, f'/api/auth/status HTTP {status}'
    auth_enabled = bool(auth_status.get('enabled'))
    log(f'PASS /api/auth/status (enabled={auth_enabled})')

    if not auth_enabled:
        expect_json('/api/projects', 'projects')
        expect_json('/api/knowledge/entries', 'entries')
        expect_json('/api/openapi.json', 'paths')
        return 0

    # Fail-closed verification: protected project list must reject anonymous callers.
    status, _items, _raw, _data = call('GET', '/api/projects')
    assert status in (401, 403), f'/api/projects unauthenticated expected 401/403, got {status}'
    log(f'PASS /api/projects unauthenticated rejected ({status})')

    resolved_user = (username or os.getenv('BID_SMOKE_USERNAME') or os.getenv('BID_ADMIN_USERNAME') or '').strip()
    resolved_password = password or os.getenv('BID_SMOKE_PASSWORD') or os.getenv('BID_ADMIN_PASSWORD') or ''
    if not resolved_user or not resolved_password:
        if require_auth:
            raise AssertionError(
                '已启用认证但未提供账号密码；请传入 --username/--password 或配置 '
                'BID_SMOKE_USERNAME/BID_SMOKE_PASSWORD（或 BID_ADMIN_USERNAME/BID_ADMIN_PASSWORD）'
            )
        log('INFO 已启用认证但未提供凭据，已跳过登录后检查（传 --username/--password 可执行完整登录冒烟）')
        expect_json('/api/openapi.json', 'paths')
        return 0

    status, items, _raw, login_data = call('POST', '/api/auth/login', body={'username': resolved_user, 'password': resolved_password})
    assert status == 200, f'/api/auth/login failed HTTP {status}'
    csrf = str(login_data.get('csrf_token') or '')
    session_token = _extract_cookie(items, 'bid_session')
    assert csrf and session_token, '/api/auth/login missing csrf_token or bid_session cookie'
    auth_headers = {'Cookie': f'bid_session={session_token}', 'X-CSRF-Token': csrf}

    try:
        status, _items, _raw, me_data = call('GET', '/api/auth/me', auth_headers=auth_headers)
        assert status == 200 and isinstance(me_data.get('user'), dict), '/api/auth/me failed'
        is_admin = bool(me_data['user'].get('is_admin'))
        log(f'PASS /api/auth/me (is_admin={is_admin})')
        expect_json('/api/projects', 'projects', auth_headers)
        status, _items, _raw, _data = call('GET', '/api/knowledge/entries', auth_headers=auth_headers)
        if is_admin:
            assert status == 200, f'/api/knowledge/entries HTTP {status}'
            log('PASS /api/knowledge/entries')
        else:
            assert status == 403, f'/api/knowledge/entries non-admin expected 403, got {status}'
            log('PASS /api/knowledge/entries (non-admin rejected with 403 as designed)')
        expect_json('/api/openapi.json', 'paths', auth_headers)
    finally:
        try:
            call('POST', '/api/auth/logout', body={}, auth_headers=auth_headers)
        except Exception:
            pass
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='HTTP smoke check (public + optional admin login)')
    parser.add_argument('--base-url', default='http://127.0.0.1:8080')
    parser.add_argument('--username', default='', help='登录用户名（或环境变量 BID_SMOKE_USERNAME / BID_ADMIN_USERNAME）')
    parser.add_argument('--password', default='', help='登录密码（建议改用环境变量，避免命令行历史留痕）')
    parser.add_argument('--require-auth', action='store_true', help='认证开启但未提供凭据时直接判失败')
    args = parser.parse_args(argv)
    try:
        return run_checks(
            args.base_url,
            username=args.username,
            password=args.password,
            require_auth=args.require_auth,
        )
    except Exception as exc:
        print(f'SMOKE FAILED: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
