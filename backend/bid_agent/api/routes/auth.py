"""Minimal account/session administration, with cookies and CSRF protection."""
import secrets
import sqlite3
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
_failures = {}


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
    from bid_agent.services.oidc_login import begin, configured
    if not configured():
        raise HTTPException(404, '未配置单点登录')
    try:
        return RedirectResponse(begin())
    except ValueError as exc:
        raise HTTPException(502, str(exc)) from exc


@router.get('/oidc/callback')
def oidc_callback(code: str, state: str):
    from bid_agent.services.oidc_login import finish
    try:
        profile = finish(code, state)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    from bid_agent.services.oidc_login import account_action, identity_hash
    from bid_agent.services.operator_settings import is_disabled
    username = profile['username']
    with transaction() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=? AND id!='local'", (username,)).fetchone()
        action = account_action(row['password_hash'] if row else None, profile['subject'])
        if action == 'local':
            raise HTTPException(409, '该用户名已有本地账号，不能用单点登录进入')
        if action == 'conflict':
            raise HTTPException(409, '该用户名已绑定其他单点身份')
        if action == 'create':
            user_id = new_id('usr')
            conn.execute(
                'INSERT INTO users VALUES(?,?,?,?,?)',
                (user_id, username, identity_hash(profile['subject']), False, now()),
            )
            row = conn.execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()
        if is_disabled(row['id']):
            raise HTTPException(401, '账号已停用')
        token = secrets.token_urlsafe(32)
        conn.execute('DELETE FROM sessions WHERE expires_at<?', (time.time(),))
        conn.execute(
            'INSERT INTO sessions VALUES(?,?,?,?)',
            (token_hash(token), row['id'], time.time() + SESSION_SECONDS, now()),
        )
    redirect = RedirectResponse('/workspace.html')
    redirect.set_cookie(
        COOKIE_NAME, token, httponly=True, samesite='lax',
        secure=env_bool('BID_COOKIE_SECURE'), max_age=SESSION_SECONDS, path='/',
    )
    return redirect


@router.post('/login')
def login(body: Credentials, request: Request, response: Response):
    if not env_bool('BID_AUTH_ENABLED'):
        raise HTTPException(409, '当前为本机单用户模式，无需登录')
    key = (request.client.host if request.client else '', body.username)
    count, until = _failures.get(key, (0, 0))
    if until < time.time():
        count = 0
    if count >= 10:
        raise HTTPException(429, '登录失败次数过多，请五分钟后重试')
    with transaction() as conn:
        row = conn.execute("SELECT * FROM users WHERE username=? AND id!='local'", (body.username,)).fetchone()
        if not row or not verify_password(body.password, row['password_hash']):
            if len(_failures) >= 1024:
                _failures.pop(next(iter(_failures)))
            _failures[key] = (count+1, time.time()+300)
            raise HTTPException(401, '用户名或密码错误')
        _failures.pop(key, None)
        token = secrets.token_urlsafe(32)
        conn.execute('DELETE FROM sessions WHERE expires_at<?', (time.time(),))
        conn.execute('INSERT INTO sessions VALUES(?,?,?,?)',
                     (token_hash(token), row['id'], time.time()+SESSION_SECONDS, now()))
    response.set_cookie(COOKIE_NAME, token, httponly=True, samesite='strict',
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
    from bid_agent.services.operator_settings import set_user_disabled
    with transaction() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=? AND id!='local'", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, '用户不存在')
        conn.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))
    set_user_disabled(user_id, True)
    return {'id': user_id, 'disabled': True}


@router.post('/users/{user_id}/enable')
def enable_user(user_id: str, actor: Principal = Depends(legacy_admin)):
    from bid_agent.services.operator_settings import set_user_disabled
    with transaction() as conn:
        row = conn.execute("SELECT id FROM users WHERE id=? AND id!='local'", (user_id,)).fetchone()
        if not row:
            raise HTTPException(404, '用户不存在')
    set_user_disabled(user_id, False)
    return {'id': user_id, 'disabled': False, 'actor': actor.id}
