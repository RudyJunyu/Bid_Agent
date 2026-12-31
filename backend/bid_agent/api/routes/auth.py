"""Account/session administration, with cookies and CSRF protection."""
import hmac
import secrets
import sqlite3
import threading
import time
from dataclasses import asdict

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from bid_agent.core.identity import Principal
from bid_agent.core.security import (COOKIE_NAME, SESSION_SECONDS, csrf_token, current_user,
                                     hash_password, legacy_admin, token_hash, verify_password)
from bid_agent.core.settings import env_bool
from bid_agent.repositories.platform import new_id, now, transaction

router = APIRouter(prefix='/auth', tags=['identity'])

# Sliding-window login failure timestamps per bucket ('acct:<name>' and 'ip:<addr>').
# Active buckets are never FIFO-dropped to make room for fake usernames (which used
# to let attackers wash away real failure counters).
_failures: dict[str, list[float]] = {}
_FAIL_LOCK = threading.Lock()
_FAILURE_WINDOW_SECONDS = 300
_ACCOUNT_FAILURE_LIMIT = 10
_IP_FAILURE_LIMIT = 50
_MAX_FAILURE_BUCKETS = 20000
_DUMMY_PASSWORD_HASH = hash_password('bid-agent-timing-equalizer')


def _reset_login_failures() -> None:
    with _FAIL_LOCK:
        _failures.clear()


def _record_failure_and_count(keys: tuple[str, ...]) -> tuple[int, ...]:
    now_ts = time.time()
    cutoff = now_ts - _FAILURE_WINDOW_SECONDS
    with _FAIL_LOCK:
        counts = []
        for key in keys:
            entries = [ts for ts in _failures.get(key, []) if ts > cutoff]
            entries.append(now_ts)
            _failures[key] = entries
            counts.append(len(entries))
        if len(_failures) > _MAX_FAILURE_BUCKETS:
            for k in [k for k, ts_list in _failures.items() if not ts_list or ts_list[-1] <= cutoff]:
                _failures.pop(k, None)
        if len(_failures) > _MAX_FAILURE_BUCKETS:
            # Evict low-count spray buckets before high-count failure buckets so
            # flooding many one-off usernames cannot wash out a real target bucket.
            ordered = sorted(_failures.items(), key=lambda item: (len(item[1]), item[1][-1] if item[1] else 0))
            excess = len(_failures) - _MAX_FAILURE_BUCKETS
            for k, _ in ordered[:excess]:
                if k not in keys:
                    _failures.pop(k, None)
        return tuple(counts)


def _bucket_count(key: str) -> int:
    cutoff = time.time() - _FAILURE_WINDOW_SECONDS
    with _FAIL_LOCK:
        return sum(1 for ts in _failures.get(key, []) if ts > cutoff)


def _clear_failures(*keys: str) -> None:
    with _FAIL_LOCK:
        for key in keys:
            _failures.pop(key, None)


def _new_session(conn, user_id: str) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute('DELETE FROM sessions WHERE expires_at<?', (time.time(),))
    conn.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                 (token_hash(token), user_id, time.time() + SESSION_SECONDS, now()))
    return token


class Credentials(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class NewUser(BaseModel):
    username: str = Field(pattern=r'^[A-Za-z0-9_.@-]{3,64}$')
    password: str = Field(min_length=12, max_length=256)
    is_admin: bool = False


class PasswordReset(BaseModel):
    password: str = Field(min_length=12, max_length=256)


@router.get('/status')
def auth_status():
    from bid_agent.services.oidc_login import configured
    return {'enabled': env_bool('BID_AUTH_ENABLED'), 'oidc': configured()}


@router.get('/oidc/start')
def oidc_start():
    from bid_agent.services.oidc_login import begin_with_metadata, configured
    if not configured():
        raise HTTPException(404, '未配置单点登录')
    try:
        url, metadata = begin_with_metadata()
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc
    response = RedirectResponse(url)
    # Bind the OAuth `state` to this browser via an HttpOnly cookie so an attacker
    # cannot feed their own authorization callback URL to a victim (login CSRF).
    response.set_cookie(
        'bid_oidc_state', metadata['state'], httponly=True, samesite='lax',
        secure=env_bool('BID_COOKIE_SECURE'), max_age=600, path='/',
    )
    return response


@router.get('/oidc/callback')
def oidc_callback(request: Request, code: str, state: str):
    from bid_agent.services.oidc_login import account_action, configured, finish, identity_hash
    from bid_agent.services.operator_settings import is_disabled
    if not configured():
        raise HTTPException(404, '未配置单点登录')
    cookie_state = request.cookies.get('bid_oidc_state', '')
    if not state or not cookie_state or not hmac.compare_digest(cookie_state, state):
        raise HTTPException(400, '登录状态与当前浏览器不匹配，请从登录页重新发起单点登录')
    try:
        profile = finish(code, state)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    issuer = str(profile.get('issuer') or '')
    expected_hash = identity_hash(profile['subject'], issuer)
    username = profile['username']
    # Serialize writes (immediate=True also takes the PG advisory write lock), so
    # pre-check + INSERT does not race with other writers and never aborts a PG txn.
    with transaction(immediate=True) as conn:
        row = conn.execute("SELECT * FROM users WHERE username=? AND id!='local'", (username,)).fetchone()
        action = account_action(row['password_hash'] if row else None, profile['subject'], issuer)
        if action == 'local':
            raise HTTPException(409, '该用户名已有本地账号，不能用单点登录进入')
        if action == 'conflict':
            raise HTTPException(409, '该用户名已绑定其他单点身份')
        if action == 'create':
            user_id = new_id('usr')
            conn.execute(
                'INSERT INTO users VALUES(?,?,?,?,?)',
                (user_id, username, expected_hash, False, now()),
            )
            row = conn.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        elif row['password_hash'] != expected_hash:
            # One-time transparent upgrade of legacy unsalted sha256(sub) markers.
            conn.execute('UPDATE users SET password_hash=? WHERE id=?', (expected_hash, row['id']))
        if is_disabled(row['id']):
            raise HTTPException(401, '账号已停用')
        token = _new_session(conn, row['id'])
    redirect = RedirectResponse('/workspace.html')
    redirect.delete_cookie('bid_oidc_state', path='/')
    redirect.set_cookie(
        COOKIE_NAME, token, httponly=True, samesite='lax',
        secure=env_bool('BID_COOKIE_SECURE'), max_age=SESSION_SECONDS, path='/',
    )
    return redirect


@router.post('/login')
def login(body: Credentials, request: Request, response: Response):
    if not env_bool('BID_AUTH_ENABLED'):
        raise HTTPException(409, '当前为本机单用户模式，无需登录')
    from bid_agent.services.operator_settings import OperatorSettingsError, is_disabled

    username = body.username.strip()
    acct_key = f'acct:{username.lower()}'
    ip_key = f'ip:{request.client.host if request.client else ""}'
    with transaction() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=? AND id!='local'", (username,)).fetchone()
    # Always verify (or dummy-verify) the password BEFORE deciding on 429 so that
    # an attacker failing 10 times with a victim's username cannot lock out the
    # legitimate user who supplies the correct password.
    password_ok = (
        verify_password(body.password, row['password_hash'])
        if row is not None
        else (verify_password(body.password, _DUMMY_PASSWORD_HASH) and False)
    )
    if not password_ok:
        # Once an IP is over its failure budget, reject without allocating new
        # account buckets so IP spoofing/spraying cannot evict victim buckets.
        if _bucket_count(ip_key) > _IP_FAILURE_LIMIT:
            raise HTTPException(429, '登录失败次数过多，请五分钟后重试')
        acct_count, ip_count = _record_failure_and_count((acct_key, ip_key))
        if acct_count > _ACCOUNT_FAILURE_LIMIT or ip_count > _IP_FAILURE_LIMIT:
            raise HTTPException(429, '登录失败次数过多，请五分钟后重试')
        raise HTTPException(401, '用户名或密码错误')
    try:
        disabled = is_disabled(row['id'])
    except OperatorSettingsError as exc:
        raise HTTPException(500, str(exc)) from exc
    if disabled:
        raise HTTPException(403, '账号已停用')
    _clear_failures(acct_key)

    token = ''
    with transaction(immediate=True) as conn:
        token = _new_session(conn, row['id'])
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite='lax',
                        secure=env_bool('BID_COOKIE_SECURE'), max_age=SESSION_SECONDS, path='/')
    return {'user': {'id': row['id'], 'username': row['username'], 'is_admin': bool(row['is_admin'])},
            'csrf_token': csrf_token(token)}


@router.get('/me')
def me(request: Request, user: Principal = Depends(current_user)):
    return {'user': asdict(user), 'csrf_token': csrf_token(request.cookies[COOKIE_NAME])
            if env_bool('BID_AUTH_ENABLED') else ''}


@router.post('/logout')
def logout(request: Request, response: Response, user: Principal = Depends(current_user)):
    with transaction() as conn:
        conn.execute('DELETE FROM sessions WHERE token_hash=?', (token_hash(request.cookies.get(COOKIE_NAME, '')),))
    response.delete_cookie(COOKIE_NAME, path='/')
    return {'logged_out': True}


@router.post('/users', status_code=201)
def create_user(body: NewUser, actor: Principal = Depends(legacy_admin)):
    if body.username == '__local__':
        raise HTTPException(422, '保留用户名')
    user_id = new_id('usr')
    try:
        with transaction() as conn:
            conn.execute('INSERT INTO users VALUES(?,?,?,?,?)',
                         (user_id, body.username, hash_password(body.password), body.is_admin, now()))
    except sqlite3.IntegrityError as exc:
        raise HTTPException(409, '用户名已存在') from exc
    return {'id': user_id, 'username': body.username, 'is_admin': body.is_admin}


@router.post('/users/{user_id}/password')
def reset_password(user_id: str, body: PasswordReset, actor: Principal = Depends(legacy_admin)):
    with transaction() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=? AND id!='local'", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, '用户不存在')
        conn.execute('UPDATE users SET password_hash=? WHERE id=?', (hash_password(body.password), user_id))
        conn.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
    return {'id': user_id, 'password_reset': True, 'actor': actor.id}


@router.post('/users/{user_id}/disable')
def disable_user(user_id: str, actor: Principal = Depends(legacy_admin)):
    if user_id == actor.id:
        raise HTTPException(400, '不能停用当前登录账号')
    from bid_agent.services.operator_settings import OperatorSettingsError, set_user_disabled
    with transaction() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=? AND id!='local'", (user_id,)).fetchone()
    if not row:
        raise HTTPException(404, '用户不存在')
    # Persist the disabled flag FIRST (fail-closed: current_user and login check it
    # on every call), then delete sessions. If session cleanup fails, requests are
    # still rejected because `current_user` checks `is_disabled` every time.
    try:
        set_user_disabled(user_id, True)
    except (OperatorSettingsError, OSError) as exc:
        raise HTTPException(500, f'停用配置写入失败，账号未停用：{exc}') from exc
    with transaction(immediate=True) as conn:
        conn.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
    return {'id': user_id, 'disabled': True}


@router.post('/users/{user_id}/enable')
def enable_user(user_id: str, actor: Principal = Depends(legacy_admin)):
    from bid_agent.services.operator_settings import OperatorSettingsError, set_user_disabled
    with transaction() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=? AND id!='local'", (user_id,)).fetchone()
    if not row:
        raise HTTPException(404, '用户不存在')
    try:
        set_user_disabled(user_id, False)
    except (OperatorSettingsError, OSError) as exc:
        raise HTTPException(500, f'启用配置写入失败：{exc}') from exc
    return {'id': user_id, 'disabled': False, 'actor': actor.id}
