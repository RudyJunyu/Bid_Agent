"""Regression tests for ops scripts (#8): smoke_test, schema excel export, drill helpers."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(name: str):
    path = ROOT / 'scripts' / f'{name}.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


# 预设测试口令与会话值，仅用于本测试进程内的内存假 HTTP 服务，不对应任何真实账号。
_PRESET_USER = 'preset_admin'
_PRESET_PASSWORD = 'preset-password-123456'
_PRESET_TOKEN = 'preset-session-token-abcdef'


def _make_handler(auth_enabled: bool, state: dict[str, Any]):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, status: int, payload: dict | bytes | str, headers: list[tuple[str, str]] | None = None):
            if isinstance(payload, dict):
                body = json.dumps(payload).encode('utf-8')
                ctype = 'application/json'
            elif isinstance(payload, str):
                body = payload.encode('utf-8')
                ctype = 'text/plain; charset=utf-8'
            else:
                body = payload
                ctype = 'application/octet-stream'
            self.send_response(status)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body)))
            for key, value in headers or []:
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _is_authed(self) -> bool:
            cookie = self.headers.get('Cookie', '')
            return f'bid_session={_PRESET_TOKEN}' in cookie

        def do_GET(self):
            path = self.path.split('?', 1)[0]
            if path == '/':
                self._send(200, '<html><script src="./workspace.js"></script></html>')
            elif path in ('/app.js', '/styles.css', '/healthz'):
                self._send(200, 'ok')
            elif path in ('/api/health', '/api/ready'):
                self._send(200, {'status': 'ok'})
            elif path == '/api/auth/status':
                self._send(200, {'enabled': auth_enabled, 'oidc': False})
            elif path == '/api/openapi.json':
                self._send(200, {'paths': {}})
            elif path == '/api/projects':
                if auth_enabled and not self._is_authed():
                    self._send(401, {'detail': '请先登录'})
                else:
                    self._send(200, {'projects': []})
            elif path == '/api/knowledge/entries':
                if auth_enabled and not self._is_authed():
                    self._send(401, {'detail': '请先登录'})
                else:
                    self._send(200, {'entries': []})
            elif path == '/api/auth/me':
                if self._is_authed():
                    self._send(200, {'user': {'username': _PRESET_USER, 'is_admin': True}, 'csrf_token': 'csrf-preset'})
                else:
                    self._send(401, {'detail': '请先登录'})
            else:
                self._send(404, {'detail': 'not found'})

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(length) if length else b'{}'
            try:
                body = json.loads(raw.decode('utf-8'))
            except Exception:
                body = {}
            if self.path == '/api/auth/login':
                if body.get('username') == _PRESET_USER and body.get('password') == _PRESET_PASSWORD:
                    state['logins'] = state.get('logins', 0) + 1
                    self._send(
                        200,
                        {'user': {'username': _PRESET_USER, 'is_admin': True}, 'csrf_token': 'csrf-preset'},
                        # Deliberately mark Secure to verify explicit Cookie header works on local HTTP smoke.
                        headers=[('Set-Cookie', f'bid_session={_PRESET_TOKEN}; HttpOnly; Secure; Path=/')],
                    )
                else:
                    self._send(401, {'detail': '用户名或密码错误'})
            elif self.path == '/api/auth/logout':
                if not self.headers.get('X-CSRF-Token'):
                    self._send(403, {'detail': 'CSRF 校验失败'})
                    return
                state['logouts'] = state.get('logouts', 0) + 1
                self._send(200, {'logged_out': True})
            else:
                self._send(404, {'detail': 'not found'})

    return Handler


@pytest.fixture
def local_server():
    servers = []

    def start(auth_enabled: bool) -> tuple[str, dict[str, Any]]:
        state: dict[str, Any] = {}
        server = ThreadingHTTPServer(('127.0.0.1', 0), _make_handler(auth_enabled, state))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        servers.append(server)
        host, port = server.server_address
        return f'http://{host}:{port}', state

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def _clear_cred_env(monkeypatch):
    for name in ('BID_SMOKE_USERNAME', 'BID_SMOKE_PASSWORD', 'BID_ADMIN_USERNAME', 'BID_ADMIN_PASSWORD'):
        monkeypatch.delenv(name, raising=False)


def test_smoke_test_auth_disabled_passes(local_server, monkeypatch, capsys):
    _clear_cred_env(monkeypatch)
    url, state = local_server(False)
    smoke = _load_script('smoke_test')
    assert smoke.main(['--base-url', url]) == 0
    captured = capsys.readouterr()
    assert 'PASS /api/ready' in captured.out
    assert state.get('logins', 0) == 0


def test_smoke_test_auth_enabled_full_and_guarded_modes(local_server, monkeypatch, capsys):
    _clear_cred_env(monkeypatch)
    url, state = local_server(True)
    smoke = _load_script('smoke_test')

    # Full login flow via explicit credentials; password must never appear in output.
    assert smoke.main(['--base-url', url, '--username', _PRESET_USER, '--password', _PRESET_PASSWORD]) == 0
    captured = capsys.readouterr()
    assert _PRESET_PASSWORD not in captured.out and _PRESET_PASSWORD not in captured.err
    assert _PRESET_TOKEN not in captured.out
    assert state['logins'] == 1
    assert state['logouts'] == 1

    # Env credentials also work.
    monkeypatch.setenv('BID_SMOKE_USERNAME', _PRESET_USER)
    monkeypatch.setenv('BID_SMOKE_PASSWORD', _PRESET_PASSWORD)
    assert smoke.main(['--base-url', url]) == 0
    assert state['logins'] == 2

    # Without credentials: fails closed on unauthenticated /api/projects (verified inside),
    # skips login checks by default and fails when --require-auth is set.
    _clear_cred_env(monkeypatch)
    assert smoke.main(['--base-url', url]) == 0
    assert 'INFO 已启用认证但未提供凭据' in capsys.readouterr().out
    assert smoke.main(['--base-url', url, '--require-auth']) == 1

    # Wrong password must fail and never print password.
    assert smoke.main(['--base-url', url, '--username', _PRESET_USER, '--password', 'wrong-preset-password']) == 1
    captured = capsys.readouterr()
    assert 'wrong-preset-password' not in captured.err
    assert state['logins'] == 2


def test_export_db_schema_excel_sqlite_or_pg_and_force_guard(tmp_path):
    module = _load_script('export_db_schema_excel')
    repo_workbook = module.OUTPUT_PATH
    repo_digest_before = hashlib.sha256(repo_workbook.read_bytes()).hexdigest() if repo_workbook.exists() else None

    out = tmp_path / 'schema.xlsx'
    returned = module.main(['--output', str(out)])
    assert Path(returned) == out
    assert out.exists() and zipfile.is_zipfile(out)
    with zipfile.ZipFile(out) as zf:
        workbook_xml = zf.read('xl/workbook.xml').decode('utf-8')
        assert '目录' in workbook_xml and '全部字段' in workbook_xml
        assert 'technical_requirements' in workbook_xml

    with pytest.raises(SystemExit):
        module.main(['--output', str(out)])
    assert module.main(['--output', str(out), '--force']) == out

    repo_digest_after = hashlib.sha256(repo_workbook.read_bytes()).hexdigest() if repo_workbook.exists() else None
    assert repo_digest_after == repo_digest_before, '仓库内跟踪的 xlsx 不应被测试或默认导出覆盖'


def test_collect_postgres_tables_metadata_mapping():
    module = _load_script('export_db_schema_excel')
    calls: list[str] = []

    class FakeResult:
        def __init__(self, rows):
            self._rows = rows

        def fetchall(self):
            return self._rows

        def fetchone(self):
            return self._rows[0]

    class FakeConn:
        def execute(self, sql, _params=()):
            calls.append(sql)
            assert 'pragma' not in sql.lower(), 'PG 模式不得使用 SQLite pragma'
            if 'information_schema.tables' in sql:
                return FakeResult([{'table_name': 'demo_items'}])
            if 'information_schema.columns' in sql:
                return FakeResult([
                    {
                        'table_name': 'demo_items', 'column_name': 'id',
                        'data_type': 'character varying', 'udt_name': 'varchar',
                        'is_nullable': 'NO', 'column_default': None,
                    },
                    {
                        'table_name': 'demo_items', 'column_name': 'title',
                        'data_type': 'character varying', 'udt_name': 'varchar',
                        'is_nullable': 'YES', 'column_default': "''::character varying",
                    },
                ])
            if 'table_constraints' in sql:
                return FakeResult([{'table_name': 'demo_items', 'column_name': 'id'}])
            if 'count(*)' in sql:
                return FakeResult([(7,)])
            raise AssertionError(f'unexpected SQL: {sql}')

    specs = module.collect_postgres_tables(FakeConn())
    assert len(specs) == 1
    name, cols, count = specs[0]
    assert name == 'demo_items' and count == 7
    assert cols[0]['pk'] == 1 and cols[0]['notnull'] == 1
    assert cols[1]['pk'] == 0 and cols[1]['notnull'] == 0
    assert len(calls) == 4


def test_drill_capacity_reports_clamped_rounds(monkeypatch, capsys):
    module = _load_script('drill_capacity')
    monkeypatch.setattr(module, 'timed_get', lambda _url, _t: (200, 1.0, 'ok'))
    monkeypatch.setattr('sys.argv', ['drill_capacity.py', '--rounds', '0'])
    assert module.main() == 0
    report = json.loads(capsys.readouterr().out)
    assert report['rounds'] == 1
    assert report['targets']['healthz']['latency']['count'] == 1



def test_table_exists_uses_connection_dialect(tmp_path, monkeypatch):
    import sqlite3 as _sqlite3
    from bid_agent.infrastructure import db_connection

    db_file = tmp_path / "probe.sqlite3"
    raw = _sqlite3.connect(str(db_file))
    raw.row_factory = _sqlite3.Row
    raw.execute("CREATE TABLE sample_table(id TEXT)")
    raw.commit()
    try:
        monkeypatch.setattr(db_connection, "is_postgres", lambda: True)
        assert db_connection.is_postgres_connection(raw) is False
        assert db_connection.table_exists(raw, "sample_table") is True
        assert db_connection.table_exists(raw, "missing_table") is False
        # query_dark_identity_extra must work on SQLite conn even when global DATABASE_URL is PG.
        raw.executescript(
            "CREATE TABLE enterprise_asset_fields(field_key TEXT, value TEXT, status TEXT);"
            "CREATE TABLE enterprise_assets(metadata_json TEXT);"
            "CREATE TABLE companies(company_name TEXT, short_name TEXT, credit_code TEXT, legal_representative TEXT, address TEXT, contact_person TEXT, contact_phone TEXT);"
            "CREATE TABLE company_qualifications(certificate_no TEXT);"
            "CREATE TABLE company_personnel(name TEXT);"
        )
        raw.execute(
            "INSERT INTO enterprise_asset_fields(field_key, value, status) VALUES ('contact_phone', '0755-00000000', 'approved')"
        )
        raw.commit()
        from bid_agent.repositories.assets import query_dark_identity_extra
        rows = query_dark_identity_extra(raw)
        assert {"kind": "contact_phone", "value": "0755-00000000"} in rows

        from types import SimpleNamespace

        class FakePgConn:
            def __init__(self):
                self.dialect = SimpleNamespace(name="postgresql")
                self.queries = []

            def execute(self, sql, params=()):
                self.queries.append(sql)

                class _R:
                    def fetchone(self_inner):
                        return {"exists": 1}
                return _R()

        monkeypatch.setattr(db_connection, "is_postgres", lambda: False)
        fake_pg = FakePgConn()
        assert db_connection.is_postgres_connection(fake_pg) is True
        assert db_connection.table_exists(fake_pg, "anything") is True
        assert fake_pg.queries and "information_schema.tables" in fake_pg.queries[0]

        # Project Connection wrapper (used only around PostgreSQL SQLAlchemy conns)
        wrapped = db_connection.Connection(object())
        wrapped_queries = []

        def _fake_execute(sql, params=()):
            wrapped_queries.append(sql)
            return SimpleNamespace(fetchone=lambda: {"exists": 1})

        monkeypatch.setattr(wrapped, "execute", _fake_execute)
        assert db_connection.is_postgres_connection(wrapped) is True
        assert db_connection.table_exists(wrapped, "anything") is True
        assert wrapped_queries and "information_schema.tables" in wrapped_queries[0]
    finally:
        raw.close()
