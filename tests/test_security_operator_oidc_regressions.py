"""Security regressions for login throttling, operator config, OIDC and MinerU.

All accounts, tokens, subjects and issuers in this file are fictional presets
(预设虚构数据), never real credentials or corporate identities.
"""
from __future__ import annotations

import base64
import hashlib
import secrets
import threading
import time
import urllib.parse

import pytest

from bid_agent.api.routes import auth as auth_route
from bid_agent.services import mineru_config, oidc_login, operator_settings


def _unique(prefix: str) -> str:
    return f'{prefix}_{secrets.token_hex(4)}'


def _create_preset_user(client, *, is_admin: bool = False) -> tuple[str, str, str]:
    username = _unique('preset_user')
    password = 'PresetPass-' + secrets.token_hex(6)
    resp = client.post('/auth/users', json={'username': username, 'password': password, 'is_admin': is_admin})
    assert resp.status_code == 201, resp.text
    return resp.json()['id'], username, password


def _login(client, username: str, password: str) -> tuple[int, dict]:
    client.cookies.clear()
    resp = client.post('/auth/login', json={'username': username, 'password': password})
    headers = {}
    if resp.status_code == 200:
        headers['X-CSRF-Token'] = resp.json()['csrf_token']
    return resp.status_code, {'headers': headers, 'body': resp.json() if resp.headers.get('content-type', '').startswith('application/json') else {}}


def test_login_rate_limit_never_blocks_correct_password_and_no_fifo_wash(client, tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    user_id, username, password = _create_preset_user(client)
    del user_id
    monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
    auth_route._reset_login_failures()
    try:
        for _ in range(10):
            status, _ = _login(client, username, 'wrong-password-1')
            assert status == 401
        status, _ = _login(client, username, 'wrong-password-1')
        assert status == 429
        # Correct password MUST succeed even when failure bucket is over limit.
        status, payload = _login(client, username, password)
        assert status == 200, payload
        # Successful login cleared that account's failure window.
        status, _ = _login(client, username, 'wrong-password-1')
        assert status == 401

        # IP-level spray limit rejects further wrong attempts from same source IP...
        for i in range(50):
            status, _ = _login(client, f'nonexistent_{i}', 'wrong-password-1')
            assert status in (401, 429)
        status, _ = _login(client, 'another_fake_user', 'wrong-password-1')
        assert status == 429
        # ...but still never locks out the legitimate user who knows the password.
        status, _ = _login(client, username, password)
        assert status == 200

        # Unit: FIFO eviction cannot wash out an active victim bucket with 20k+ fake buckets.
        auth_route._reset_login_failures()
        victim_key = 'acct:preset_victim'
        for _ in range(8):
            auth_route._record_failure_and_count((victim_key, 'ip:198.51.100.77'))
        for i in range(20500):
            auth_route._record_failure_and_count((f'acct:fake-{i}', f'ip:203.0.113.{i % 254}'))
        assert len(auth_route._failures.get(victim_key, [])) == 8
        assert len(auth_route._failures) <= auth_route._MAX_FAILURE_BUCKETS
    finally:
        client.cookies.clear()
        auth_route._reset_login_failures()


def test_disabled_user_rejected_on_login_and_config_corruption_never_overwritten(client, tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    user_id, username, password = _create_preset_user(client)
    monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
    try:
        status, payload = _login(client, username, password)
        assert status == 200
        assert client.get('/auth/me', headers=payload['headers']).status_code == 200

        # Mark disabled directly (cross-process write simulation): existing session
        # immediately stops working and fresh correct-password login is refused.
        operator_settings.set_user_disabled(user_id, True)
        assert client.get('/auth/me').status_code == 401
        client.cookies.clear()
        resp = client.post('/auth/login', json={'username': username, 'password': password})
        assert resp.status_code == 403
        assert auth_route.COOKIE_NAME not in client.cookies

        # Switch back to local mode to exercise admin disable route against a
        # corrupted config file: must return 500 and NEVER overwrite the file with
        # an empty disabled_user_ids list.
        monkeypatch.setenv('BID_AUTH_ENABLED', 'false')
        cfg = tmp_path / 'operator_settings.json'
        cfg.write_text('{corrupt-json', encoding='utf-8')
        resp = client.post(f'/auth/users/{user_id}/disable')
        assert resp.status_code == 500
        assert cfg.read_text(encoding='utf-8') == '{corrupt-json'

        # Corrupt config also blocks /auth/me with explicit 503 instead of silently
        # treating the user as not disabled.
        monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
        status, _ = _login(client, username, password)
        assert status == 500
        monkeypatch.setenv('BID_AUTH_ENABLED', 'false')
        cfg.unlink()
        resp = client.post(f'/auth/users/{user_id}/disable')
        assert resp.status_code == 200
        assert operator_settings.is_disabled(user_id) is True
        # Corrupt file read directly via /v1/operator-settings reports 500 clearly.
        cfg.write_text('{"disabled_user_ids": null}', encoding='utf-8')
        resp = client.get('/v1/operator-settings')
        assert resp.status_code == 500
        assert '安全策略' in resp.json()['detail']
        assert cfg.read_text(encoding='utf-8') == '{"disabled_user_ids": null}'
    finally:
        client.cookies.clear()


@pytest.mark.parametrize('bad_payload', [
    '{broken',
    '[]',
    '{"disabled_user_ids": null}',
    '{"disabled_user_ids": "u1"}',
    '{"disabled_user_ids": [123]}',
    '{"approval_levels": "abc"}',
    '{"approval_levels": null}',
    '{"approval_levels": true}',
    '{"approval_levels": 0}',
    '{"approval_levels": 3}',
])
def test_operator_settings_fail_closed_on_invalid_stored_fields(tmp_path, monkeypatch, bad_payload):
    cfg = tmp_path / 'operator_settings.json'
    cfg.write_text(bad_payload, encoding='utf-8')
    monkeypatch.setattr(operator_settings, '_OVERRIDE', cfg)
    with pytest.raises(operator_settings.OperatorSettingsError):
        operator_settings.load()
    with pytest.raises(operator_settings.OperatorSettingsError):
        operator_settings.is_disabled('preset_uid')


def test_operator_settings_atomic_unique_tmp_and_thread_safety(tmp_path, monkeypatch):
    cfg = tmp_path / 'operator_settings.json'
    # Decoy leftover .json.tmp from another process must never collide or be clobbered.
    decoy = cfg.with_suffix('.json.tmp')
    decoy.write_text('{"decoy": true}', encoding='utf-8')
    monkeypatch.setattr(operator_settings, '_OVERRIDE', cfg)
    assert operator_settings.load()['rpo_hours'] == 24
    assert operator_settings.update({'rpo_hours': 3})['rpo_hours'] == 24
    assert decoy.read_text(encoding='utf-8') == '{"decoy": true}'

    ids = [f'preset_uid_{i}' for i in range(12)]
    threads = [threading.Thread(target=operator_settings.set_user_disabled, args=(uid, True)) for uid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    loaded = operator_settings.load()
    assert sorted(loaded['disabled_user_ids']) == sorted(ids)
    assert list(tmp_path.glob('.*.tmp')) == []


def test_oidc_pkce_sub_required_issuer_hash_and_browser_state(client, tmp_path, monkeypatch):
    issuer = 'https://issuer-a.preset.invalid'
    monkeypatch.setenv('BID_OIDC_ISSUER', issuer)
    monkeypatch.setenv('BID_OIDC_CLIENT_ID', 'preset-oidc-client')
    monkeypatch.setenv('BID_OIDC_REDIRECT_URL', 'https://app.preset.invalid/api/auth/oidc/callback')
    monkeypatch.setenv('BID_COOKIE_SECURE', 'false')
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    monkeypatch.setattr(oidc_login, '_discovery', lambda: {
        'authorization_endpoint': f'{issuer}/authorize',
        'token_endpoint': f'{issuer}/token',
        'userinfo_endpoint': f'{issuer}/userinfo',
    })
    captured: dict = {}

    def fake_post(url, form):
        captured['token_form'] = dict(form)
        return {'access_token': 'preset-access-token'}

    profile_state = {'profile': {'sub': 'preset-sub-001', 'preferred_username': 'preset_oidc_user', 'email': 'preset@example.invalid'}}
    monkeypatch.setattr(oidc_login, '_post_form', fake_post)
    monkeypatch.setattr(oidc_login, '_get_json', lambda url, access: dict(profile_state['profile']))

    # Unit-level PKCE + sub + expiry + issuer hash checks.
    url, meta = oidc_login.begin_with_metadata()
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    verifier = oidc_login._STATES[meta['state']]['code_verifier']
    expected_challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode('ascii')).digest()).decode('ascii').rstrip('=')
    assert query['code_challenge'] == [expected_challenge]
    assert query['code_challenge_method'] == ['S256']
    finished = oidc_login.finish('preset-code', meta['state'])
    assert finished['subject'] == 'preset-sub-001'
    assert captured['token_form']['code_verifier'] == verifier
    with pytest.raises(ValueError):
        oidc_login.finish('preset-code', meta['state'])  # replay rejected

    # subject fallback to email is forbidden.
    url2, meta2 = oidc_login.begin_with_metadata()
    del url2
    profile_state['profile'] = {'email': 'no-sub@preset.invalid'}
    with pytest.raises(ValueError):
        oidc_login.finish('preset-code', meta2['state'])
    profile_state['profile'] = {'sub': 'preset-sub-001', 'preferred_username': 'preset_oidc_user'}

    # Expired states purged on begin.
    oidc_login._STATES['expired-preset-state'] = {'expires_at': time.time() - 1, 'code_verifier': 'x'}
    oidc_login.begin_with_metadata()
    assert 'expired-preset-state' not in oidc_login._STATES

    h_a = oidc_login.identity_hash('shared-sub', 'https://issuer-a.preset.invalid')
    h_b = oidc_login.identity_hash('shared-sub', 'https://issuer-b.preset.invalid')
    assert h_a != h_b
    assert oidc_login.account_action(h_b, 'shared-sub', 'https://issuer-a.preset.invalid') == 'conflict'
    unit_legacy = f"oidc${hashlib.sha256(b'legacy-sub').hexdigest()}"
    assert oidc_login.account_action(unit_legacy, 'legacy-sub', issuer) == 'login'

    # HTTP flow: cookie state mismatch rejected; valid flow upgrades legacy hash.
    monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
    from bid_agent.repositories.platform import new_id, now, transaction
    legacy_subject = 'legacy-sub-' + secrets.token_hex(4)
    legacy = f"oidc${hashlib.sha256(legacy_subject.encode()).hexdigest()}"
    legacy_username = _unique('preset_oidc_leg')
    with transaction(immediate=True) as conn:
        conn.execute('INSERT INTO users VALUES(?,?,?,?,?)', (
            new_id('usr'), legacy_username, legacy, 0, now(),
        ))
    try:
        start = client.get('/auth/oidc/start', follow_redirects=False)
        assert start.status_code in (302, 307), start.text
        cookie_state = client.cookies.get('bid_oidc_state')
        assert cookie_state
        state = urllib.parse.parse_qs(urllib.parse.urlparse(start.headers['location']).query)['state'][0]
        assert state == cookie_state

        # Attacker supplies callback URL to a browser without matching cookie.
        client.cookies.set('bid_oidc_state', 'attacker-state')
        bad = client.get('/auth/oidc/callback', params={'code': 'c1', 'state': state}, follow_redirects=False)
        assert bad.status_code == 400

        # Missing cookie altogether also rejected.
        client.cookies.clear()
        missing_cookie = client.get('/auth/oidc/callback', params={'code': 'c1', 'state': state}, follow_redirects=False)
        assert missing_cookie.status_code == 400

        # Proper start + callback succeeds and upgrades legacy hash.
        client.cookies.clear()
        start = client.get('/auth/oidc/start', follow_redirects=False)
        state = urllib.parse.parse_qs(urllib.parse.urlparse(start.headers['location']).query)['state'][0]
        profile_state['profile'] = {'sub': legacy_subject, 'preferred_username': legacy_username}
        callback = client.get('/auth/oidc/callback', params={'code': 'c2', 'state': state}, follow_redirects=False)
        assert callback.status_code in (302, 307), callback.text
        assert callback.headers['location'] == '/workspace.html'
        assert client.get('/auth/me').status_code == 200
        with transaction() as conn:
            row = conn.execute('SELECT password_hash FROM users WHERE username=?', (legacy_username,)).fetchone()
        assert row['password_hash'] == oidc_login.identity_hash(legacy_subject, issuer)
    finally:
        client.cookies.clear()


def test_mineru_test_requires_admin_and_persist_unique_tmp(tmp_path, monkeypatch):
    # Persistence test with decoy .tmp file and masked token note.
    override_file = tmp_path / 'mineru.json'
    decoy = override_file.with_suffix('.json.tmp')
    decoy.write_text('{"decoy": 1}', encoding='utf-8')
    monkeypatch.setattr(mineru_config, '_OVERRIDE', override_file)
    monkeypatch.setattr(mineru_config, '_runtime_overrides', {})
    mineru_config.set_runtime_override(token='preset-token-1234567890', timeout=45)
    assert decoy.read_text(encoding='utf-8') == '{"decoy": 1}'
    public = mineru_config.get_public_config()
    assert 'preset-token-1234567890' not in str(public)
    assert '数据目录' in public['note']

    # Route test via local mode principal spoofing not enough — exercise real auth.
    del override_file
    from bid_agent.api.routes.integrations import mineru_test
    from bid_agent.core.identity import Principal
    from fastapi import HTTPException

    viewer = Principal('preset_viewer_id', 'preset_viewer', False)
    with pytest.raises(HTTPException) as exc_info:
        mineru_test(user=viewer)
    assert exc_info.value.status_code == 403


def test_mineru_test_endpoint_rejects_viewer_over_http(client, tmp_path, monkeypatch):
    monkeypatch.setattr(operator_settings, '_OVERRIDE', tmp_path / 'operator_settings.json')
    viewer_id, viewer_name, viewer_pass = _create_preset_user(client, is_admin=False)
    admin_id, admin_name, admin_pass = _create_preset_user(client, is_admin=True)
    del viewer_id, admin_id
    calls = {'count': 0}
    monkeypatch.setattr(mineru_config, 'test_connection', lambda: calls.__setitem__('count', calls['count'] + 1) or {'ok': True})
    monkeypatch.setenv('BID_AUTH_ENABLED', 'true')
    try:
        status, info = _login(client, viewer_name, viewer_pass)
        assert status == 200
        denied = client.post('/v1/integrations/mineru/test', headers=info['headers'])
        assert denied.status_code == 403
        assert calls['count'] == 0

        status, info = _login(client, admin_name, admin_pass)
        assert status == 200
        allowed = client.post('/v1/integrations/mineru/test', headers=info['headers'])
        assert allowed.status_code == 200
        assert calls['count'] == 1
    finally:
        client.cookies.clear()
