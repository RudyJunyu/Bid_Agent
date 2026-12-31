"""Optional OpenID Connect login (authorization code + PKCE S256, state binding)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.parse
import urllib.request
from urllib.error import URLError

# state -> {'expires_at': float, 'code_verifier': str}
_STATES: dict[str, dict] = {}
_STATE_LOCK = threading.Lock()
_STATE_TTL_SECONDS = 600
_MAX_PENDING_STATES = 2048


def configured() -> bool:
    return bool(_issuer() and _client_id() and _redirect())


def _purge_states_locked(now_ts: float) -> None:
    expired = [key for key, entry in _STATES.items() if float(entry.get('expires_at') or 0) < now_ts]
    for key in expired:
        _STATES.pop(key, None)
    if len(_STATES) >= _MAX_PENDING_STATES:
        ordered = sorted(_STATES.items(), key=lambda item: float(item[1].get('expires_at') or 0))
        drop = len(_STATES) - _MAX_PENDING_STATES + 1
        for key, _ in ordered[:max(0, drop)]:
            _STATES.pop(key, None)


def begin() -> str:
    return begin_with_metadata()[0]


def begin_with_metadata() -> tuple[str, dict]:
    """Return (authorization URL, {'state': ...}) storing PKCE verifier by state."""
    document = _discovery()
    state = secrets.token_urlsafe(24)
    code_verifier = secrets.token_urlsafe(48)
    challenge_digest = hashlib.sha256(code_verifier.encode('ascii')).digest()
    code_challenge = base64.urlsafe_b64encode(challenge_digest).decode('ascii').rstrip('=')
    now_ts = time.time()
    with _STATE_LOCK:
        _purge_states_locked(now_ts)
        _STATES[state] = {'expires_at': now_ts + _STATE_TTL_SECONDS, 'code_verifier': code_verifier}
    query = urllib.parse.urlencode({
        'response_type': 'code',
        'client_id': _client_id(),
        'redirect_uri': _redirect(),
        'scope': 'openid email profile',
        'state': state,
        'code_challenge': code_challenge,
        'code_challenge_method': 'S256',
    })
    return f"{document['authorization_endpoint']}?{query}", {'state': state}


def finish(code: str, state: str) -> dict:
    now_ts = time.time()
    with _STATE_LOCK:
        _purge_states_locked(now_ts)
        entry = _STATES.pop(state, None) if state else None
    if not entry or float(entry.get('expires_at') or 0) < now_ts:
        raise ValueError('登录状态已过期，请重新发起单点登录')
    document = _discovery()
    token_form = {
        'grant_type': 'authorization_code',
        'code': code,
        'redirect_uri': _redirect(),
        'client_id': _client_id(),
        'client_secret': os.getenv('BID_OIDC_CLIENT_SECRET', ''),
    }
    verifier = str(entry.get('code_verifier') or '')
    if verifier:
        token_form['code_verifier'] = verifier
    token = _post_form(document['token_endpoint'], token_form)
    access = token.get('access_token') or ''
    if not access:
        raise ValueError('身份提供者没有返回访问令牌')
    profile = _get_json(document.get('userinfo_endpoint') or '', access) if document.get('userinfo_endpoint') else {}
    # Identity MUST be bound to OIDC `sub`, never to mutable email/preferred_username.
    subject = str(profile.get('sub') or '').strip()
    if not subject:
        raise ValueError('身份提供者 userinfo 缺少唯一的 sub 声明')
    username = str(profile.get('preferred_username') or profile.get('email') or subject).strip()
    username = ''.join(char for char in username if char.isalnum() or char in '_.@-')[:64]
    if len(username) < 3:
        username = f'oidc_{hashlib.sha256(f"{_issuer()}|{subject}".encode()).hexdigest()[:12]}'
    return {
        'username': username,
        'email': str(profile.get('email') or ''),
        'subject': subject,
        'issuer': _issuer(),
    }


def identity_hash(subject: str, issuer: str | None = None) -> str:
    """Issuer-bound OIDC identity marker stored in users.password_hash.

    Mixing ``issuer`` prevents the same ``sub`` string from two different identity
    providers colliding onto one account.
    """
    iss = _issuer() if issuer is None else str(issuer).strip().rstrip('/')
    digest = hashlib.sha256(f'{iss}|{subject}'.encode('utf-8')).hexdigest()
    return f'oidc${digest}'


def _legacy_identity_hash(subject: str) -> str:
    return f"oidc${hashlib.sha256(subject.encode('utf-8')).hexdigest()}"


def account_action(existing_hash: str | None, subject: str, issuer: str | None = None) -> str:
    """Return create, login, conflict, or local. Never attach OIDC to a password account.

    Legacy unsalted ``sha256(sub)`` markers are accepted once for an existing row
    so the callback can transparently upgrade them to issuer-bound hashes.
    """
    if not existing_hash:
        return 'create'
    expected = identity_hash(subject, issuer)
    if len(existing_hash) == len(expected) and hmac.compare_digest(existing_hash, expected):
        return 'login'
    legacy = _legacy_identity_hash(subject)
    if len(existing_hash) == len(legacy) and hmac.compare_digest(existing_hash, legacy):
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
    except (URLError, json.JSONDecodeError, TimeoutError, OSError) as exc:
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
    except (URLError, json.JSONDecodeError, TimeoutError, OSError) as exc:
        raise ValueError(f'换取登录令牌失败：{exc}') from exc
    return payload if isinstance(payload, dict) else {}
