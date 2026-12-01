"""Optional OpenID Connect login. Disabled until the issuer and client are configured."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
import urllib.request
from urllib.error import URLError

_STATES: dict[str, float] = {}


def configured() -> bool:
    return bool(_issuer() and _client_id() and _redirect())


def begin() -> str:
    document = _discovery()
    state = secrets.token_urlsafe(24)
    _STATES[state] = time.time() + 600
    query = urllib.parse.urlencode({
        'response_type': 'code',
        'client_id': _client_id(),
        'redirect_uri': _redirect(),
        'scope': 'openid email profile',
        'state': state,
    })
    return f"{document['authorization_endpoint']}?{query}"


def finish(code: str, state: str) -> dict:
    expires = _STATES.pop(state, 0)
    if not state or expires < time.time():
        raise ValueError('登录状态已过期，请重新发起单点登录')
    document = _discovery()
    token = _post_form(document['token_endpoint'], {
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': _redirect(),
        'client_id': _client_id(),
        'client_secret': os.getenv('BID_OIDC_CLIENT_SECRET', ''),
    })
    access = token.get('access_token') or ''
    if not access:
        raise ValueError('身份提供者没有返回访问令牌')
    profile = _get_json(document.get('userinfo_endpoint') or '', access) if document.get('userinfo_endpoint') else {}
    subject = str(profile.get('sub') or profile.get('email') or profile.get('preferred_username') or '').strip()
    username = str(profile.get('preferred_username') or profile.get('email') or subject).strip()
    username = ''.join(char for char in username if char.isalnum() or char in '_.@-')[:64]
    if len(username) < 3 or not subject:
        raise ValueError('身份提供者没有返回可用的用户名')
    return {'username': username, 'email': str(profile.get('email') or ''), 'subject': subject}


def identity_hash(subject: str) -> str:
    """Stable marker for an OIDC account. It is not a password hash."""
    digest = hashlib.sha256(subject.encode()).hexdigest()
    return f'oidc${digest}'


def account_action(existing_hash: str | None, subject: str) -> str:
    """Return create, login, conflict, or local. Never attach OIDC to a password account."""
    if not existing_hash:
        return 'create'
    expected = identity_hash(subject)
    if len(existing_hash) == len(expected) and hmac.compare_digest(existing_hash, expected):
        return 'login'
    if existing_hash.startswith('oidc$'):
        return 'conflict'
    return 'local'


def _issuer() -> str:
    return os.getenv('BID_OIDC_ISSUER', '').strip().rstrip('/')


def _client_id() -> str:
    return os.getenv('BID_OIDC_CLIENT_ID', '').strip()


def _redirect() -> str:
    return os.getenv('BID_OIDC_REDIRECT_URL', '').strip()


def _discovery() -> dict:
    if not configured():
        raise ValueError('未配置 OIDC。需要 BID_OIDC_ISSUER、BID_OIDC_CLIENT_ID、BID_OIDC_REDIRECT_URL')
    return _get_json(f'{_issuer()}/.well-known/openid-configuration', '')


def _get_json(url: str, access_token: str) -> dict:
    request = urllib.request.Request(url)
    if access_token:
        request.add_header('Authorization', f'Bearer {access_token}')
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except (URLError, json.JSONDecodeError, TimeoutError) as exc:
        raise ValueError(f'无法连接身份提供者：{exc}') from exc
    if not isinstance(payload, dict):
        raise ValueError('身份提供者返回了无法识别的内容')
    return payload


def _post_form(url: str, form: dict) -> dict:
    data = urllib.parse.urlencode(form).encode()
    request = urllib.request.Request(url, data=data, method='POST')
    request.add_header('Content-Type', 'application/x-www-form-urlencoded')
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except (URLError, json.JSONDecodeError, TimeoutError) as exc:
        raise ValueError(f'换取登录令牌失败：{exc}') from exc
    return payload if isinstance(payload, dict) else {}
