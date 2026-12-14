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


def test_model_content_logging_is_opt_in(monkeypatch):
    from bid_agent.infrastructure import llm_client
    printed = []
    monkeypatch.setattr(llm_client, '_safe_print', lambda *args, **kwargs: printed.append(args))
    monkeypatch.delenv('LLM_LOG_CONTENT', raising=False)
    llm_client._log_model_content('敏感招标正文')
    assert printed == []
    monkeypatch.setenv('LLM_LOG_CONTENT', 'true')
    llm_client._log_model_content('调试输出')
    assert printed == [('调试输出',)]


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


def test_viewer_cannot_upload_global_export_template():
    from fastapi import HTTPException
    from bid_agent.api.routes.bids import upload_export_template
    from bid_agent.core.identity import Principal

    with pytest.raises(HTTPException) as error:
        upload_export_template(file=None, label='viewer', user=Principal('viewer', 'viewer', False))
    assert error.value.status_code == 403


def test_image_analysis_reuses_parsed_context_without_reparsing(monkeypatch):
    import asyncio
    from bid_agent.parsing import image_analysis

    monkeypatch.setattr(image_analysis, 'extract_document_images', lambda *_args: [Path('image.png')])
    monkeypatch.setattr(image_analysis, '_ocr_image', lambda *_args: '证书编号 123')
    monkeypatch.setattr(image_analysis, '_image_to_data_url', lambda *_args: '')
    monkeypatch.setattr(image_analysis, '_image_to_thumbnail_data_url', lambda *_args: '')

    async def annotate(**kwargs):
        assert '已有章节上下文' in kwargs['context']
        return '证书图片'

    monkeypatch.setattr(image_analysis, '_annotate_image', annotate)
    monkeypatch.setattr(
        image_analysis,
        'parse_document_to_markdown',
        lambda **_kwargs: (_ for _ in ()).throw(AssertionError('不应重复解析原件')),
    )
    items = asyncio.run(image_analysis.analyze_document_images(
        document='tender.docx', llm=object(), context='已有章节上下文',
    ))
    assert items[0].ai_note == '证书图片'


def test_oidc_disabled_by_default(client):
    status = client.get('/auth/status')
    assert status.status_code == 200
    assert status.json()['oidc'] is False
    missing = client.get('/auth/oidc/start')
    assert missing.status_code == 404


def test_backup_tries_windows_pipes():
    assert 'npipe:////./pipe/docker_engine' in backup_data.WINDOWS_PIPES
    assert backup_data.WINDOWS_PIPES[0] == ''
