"""S3 config, persistent vectors, custom templates, OIDC switch, and backup retry hosts."""
import importlib.util
import json
from pathlib import Path

import pytest

from bid_agent.infrastructure.s3_store import S3ConfigError, build_s3_store
from bid_agent.services import vector_index
from bid_agent.services.custom_templates import get_custom, register

_BACKUP = importlib.util.spec_from_file_location(
    'backup_data', Path(__file__).resolve().parents[1] / 'scripts' / 'backup_data.py',
)
backup_data = importlib.util.module_from_spec(_BACKUP)
_BACKUP.loader.exec_module(backup_data)


def test_s3_requires_endpoint(monkeypatch):
    monkeypatch.delenv('BID_S3_ENDPOINT', raising=False)
    monkeypatch.delenv('BID_S3_BUCKET', raising=False)
    monkeypatch.delenv('BID_S3_ACCESS_KEY', raising=False)
    monkeypatch.delenv('BID_S3_SECRET_KEY', raising=False)
    with pytest.raises(S3ConfigError):
        build_s3_store()


def test_vector_index_persists_and_matches(tmp_path, monkeypatch):
    monkeypatch.setattr(vector_index, 'directory', lambda: tmp_path)
    vector_index.save('idx_demo', [
        {'id': 'req:1', 'title': '运维值班', 'text': '提供7x24运维值班与应急预案', 'source_type': 'requirement', 'source_id': '1'},
        {'id': 'req:2', 'title': '货物清单', 'text': '服务器与交换机采购数量', 'source_type': 'requirement', 'source_id': '2'},
    ])
    loaded = vector_index.load('idx_demo')
    assert len(loaded) == 2
    query = vector_index.embed('运维值班应急')
    scores = [(item['id'], vector_index.cosine(query, item['vector'])) for item in loaded]
    scores.sort(key=lambda item: item[1], reverse=True)
    assert scores[0][0] == 'req:1'


def test_custom_template_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setattr('bid_agent.services.custom_templates._OVERRIDE', tmp_path / 'custom_templates.json')
    saved = register(template_id='tpl_demo', label='单位封面', object_key='ab/cd.docx', file_name='cover.docx')
    assert saved['source_key'] == 'ab/cd.docx'
    assert get_custom('tpl_demo')['label'] == '单位封面'
    assert json.loads((tmp_path / 'custom_templates.json').read_text(encoding='utf-8'))


def test_oidc_does_not_bind_a_local_password(client):
    del client
    from bid_agent.core.security import hash_password
    from bid_agent.services.oidc_login import account_action, identity_hash
    subject = 'oidc-subject-1'
    assert account_action(None, subject) == 'create'
    assert account_action(identity_hash(subject), subject) == 'login'
    assert account_action(identity_hash('other-subject'), subject) == 'conflict'
    assert account_action(hash_password('correct-horse-battery'), subject) == 'local'


def test_s3_cache_checks_content_hash(tmp_path):
    import hashlib
    from bid_agent.infrastructure.object_store import LocalObjectStore
    from bid_agent.infrastructure.s3_store import S3ConfigError, S3ObjectStore
    cache = LocalObjectStore(tmp_path)
    store = S3ObjectStore(
        endpoint='http://example.invalid', bucket='bid', access_key='key', secret_key='secret', cache=cache,
    )
    store._request = lambda *_args, **_kwargs: b'not-the-object'
    with pytest.raises(S3ConfigError):
        store.path('ab/' + ('a' * 64) + '.pdf')
    payload = b'hello-object'
    digest = hashlib.sha256(payload).hexdigest()
    key = f'{digest[:2]}/{digest}.pdf'
    store._request = lambda *_args, **_kwargs: payload
    assert store.path(key).read_bytes() == payload
    store._request = lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('cached object should not be downloaded again'))
    assert store.path(key).read_bytes() == payload


def test_pdf_conversion_uses_writable_profile(tmp_path):
    from bid_agent.infrastructure.pdf_convert import libreoffice_args, libreoffice_env
    root = tmp_path / 'pdf'
    args = libreoffice_args('soffice', root, root / 'input.docx')
    assert any(item.startswith('-env:UserInstallation=') for item in args)
    env = libreoffice_env(root)
    assert env['HOME'] == str(root)


def test_mineru_override_is_shared_and_auth_failure_is_not_ok(tmp_path, monkeypatch):
    from bid_agent.services import mineru_config
    monkeypatch.setattr(mineru_config, '_OVERRIDE', tmp_path / 'mineru.json')
    mineru_config._runtime_overrides.clear()
    mineru_config.set_runtime_override(token='persisted-token-1234', timeout=40)
    mineru_config._runtime_overrides.clear()
    assert mineru_config._token() == 'persisted-token-1234'
    assert mineru_config._timeout() == 40

    class Response:
        status_code = 401
        text = 'unauthorized'

    monkeypatch.setattr(mineru_config.requests, 'get', lambda *_args, **_kwargs: Response())
    assert mineru_config.test_connection()['ok'] is False


def test_refine_running_job_is_not_started_twice(tmp_path, monkeypatch):
    import os
    import time
    from bid_agent.core.identity import Principal
    from bid_agent.services import refine_jobs
    monkeypatch.setattr(refine_jobs, '_OVERRIDE', tmp_path)
    version = 'dv_refine'
    refine_jobs._write(version, {
        'status': 'running', 'pid': os.getpid(), 'started_at': time.time(),
        'document_version_id': version, 'error': '',
    })
    called = {}
    monkeypatch.setattr(refine_jobs, '_run', lambda **_kwargs: called.setdefault('ran', True))
    result = refine_jobs.start(
        version, 'prj', 'job', {}, Principal('local', '__local__', True),
        llm_vendor=None, llm_model=None,
    )
    assert result['status'] == 'running'
    assert 'ran' not in called
    refine_jobs._write(version, {
        'status': 'running', 'pid': -1, 'started_at': time.time(),
        'document_version_id': version, 'error': '',
    })
    assert refine_jobs.read(version)['status'] == 'failed'


def test_oidc_disabled_by_default(client):
    status = client.get('/auth/status')
    assert status.status_code == 200
    assert status.json()['oidc'] is False
    missing = client.get('/auth/oidc/start')
    assert missing.status_code == 404


def test_backup_tries_windows_pipes():
    assert 'npipe:////./pipe/docker_engine' in backup_data.WINDOWS_PIPES
    assert backup_data.WINDOWS_PIPES[0] == ''
