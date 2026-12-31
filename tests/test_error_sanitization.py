"""Regressions for error redaction, prompts single-definition and schema deduplication."""
from __future__ import annotations

import ast
import json
import logging
from pathlib import Path

from bid_agent.services import analysis_workflow

ROOT = Path(__file__).resolve().parents[1]


def _raise_with_secrets(secret: str) -> Exception:
    try:
        raise RuntimeError(f'open /app/storage/secret.pdf failed using {secret} at C:\\srv\\backend\\x.py')
    except RuntimeError as exc:
        return exc


def test_exception_traceback_tail_redacts_secrets_and_server_paths(monkeypatch, caplog):
    secret = 'sk-' 'preset-secret-value-1234567890'
    monkeypatch.setenv('PRESET_TEST_API_KEY', secret)
    monkeypatch.delenv('BID_DEBUG_ERRORS', raising=False)
    exc = _raise_with_secrets(secret)

    with caplog.at_level(logging.ERROR, logger='bid_agent.services.analysis_workflow'):
        summary = analysis_workflow._exception_traceback_tail(exc)

    assert summary.startswith('RuntimeError:')
    assert secret not in summary
    assert '/app/storage' not in summary
    assert 'C:\\srv' not in summary
    # Server log keeps diagnostic tracebacks but also redacts secrets.
    assert 'Traceback' in caplog.text
    assert secret not in caplog.text
    event = json.loads(analysis_workflow._stream_event('error', message='失败', traceback=summary))
    assert event['type'] == 'error' and event['traceback'] == summary


def test_exception_traceback_tail_debug_mode_still_never_leaks_paths_or_keys(monkeypatch):
    secret = 'sk-debug-secret-9876543210'
    monkeypatch.setenv('PRESET_DEBUG_API_KEY', secret)
    monkeypatch.setenv('BID_DEBUG_ERRORS', 'true')
    exc = _raise_with_secrets(secret)
    summary = analysis_workflow._exception_traceback_tail(exc)
    assert secret not in summary
    assert '/app/storage' not in summary
    assert 'C:\\srv' not in summary
    assert 'test_error_sanitization.py:' in summary


def test_exception_traceback_tail_strips_url_password():
    exc = RuntimeError('connect postgresql://preset_user:supersecretpass123@postgres:5432/db failed')
    summary = analysis_workflow._exception_traceback_tail(exc)
    assert 'supersecretpass123' not in summary
    assert 'postgresql://[redacted]@postgres' in summary


def test_prompts_have_no_shadowed_top_level_functions():
    rel = ROOT / 'backend' / 'bid_agent' / 'analysis' / 'prompts.py'
    tree = ast.parse(rel.read_text(encoding='utf-8'))
    names = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
    assert len(names) == len(set(names))

    from bid_agent.analysis import prompts

    builders = [
        prompts.build_technical_scoring_messages,
        prompts.build_qualification_compliance_messages,
        prompts.build_business_content_messages,
        prompts.build_business_scoring_messages,
    ]
    for builder in builders:
        plain = builder('预设正文内容')
        contextual = builder('预设正文内容', global_context='项目名称：预设项目')
        assert plain[0]['content'] == contextual[0]['content']
        assert '【全局项目信息和章节树】' not in plain[1]['content']
        assert '【全局项目信息和章节树】' in contextual[1]['content']
        assert '预设项目' in contextual[1]['content']


def test_knowledge_export_response_has_no_server_db_path(client):
    response = client.get('/knowledge/export')
    assert response.status_code == 200
    data = response.json()
    assert 'store' in data
    assert 'db_path' not in data



def test_mineru_test_connection_business_codes(monkeypatch):
    from bid_agent.services import mineru_config

    class MockResp:
        def __init__(self, status, payload=None, text=""):
            self.status_code = status
            self._payload = payload
            self.text = text

        def json(self):
            if self._payload is None:
                raise ValueError("not json")
            return self._payload

    monkeypatch.setenv("MINERU_API_TOKEN", "preset-mineru-token-abcdef123456")
    monkeypatch.setattr(mineru_config, "_runtime_overrides", {}, raising=False)

    cases = [
        (MockResp(401, text="unauthorized"), False),
        (MockResp(403, text="forbidden"), False),
        (MockResp(200, {"code": -60012, "msg": "task not found or expire"}), True),
        (MockResp(200, {"code": 0, "msg": "ok"}), True),
        (MockResp(200, {"msgCode": "A0202", "msg": "user authenticate failed"}), False),
        (MockResp(200, None, text="<html>bad gateway</html>"), False),
        (MockResp(500, text="server error"), False),
        (MockResp(200, {"code": -60099, "msg": "other business error"}), False),
    ]
    for resp, expected_ok in cases:
        monkeypatch.setattr(mineru_config.requests, "get", lambda *_a, _r=resp, **_k: _r)
        out = mineru_config.test_connection()
        assert out["ok"] is expected_ok, (resp.status_code, out)
        assert "preset-mineru-token-abcdef123456" not in str(out)
