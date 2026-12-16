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


def test_llm_usage_is_recorded_for_json_and_async_calls(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from bid_agent.infrastructure.llm_client import LLM_Invoke

    def _response(content):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=content))],
            usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )

    class _SyncCompletions:
        def create(self, **_kwargs):
            return _response('{}')

    class _AsyncCompletions:
        async def create(self, **_kwargs):
            return _response('{"ok": true}')

    monkeypatch.delenv('LLM_FALLBACK_MODELS', raising=False)
    llm = LLM_Invoke(model='test-model', api_key='test-key', base_url='http://127.0.0.1:9/v1')
    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=_SyncCompletions()))
    llm.async_client = SimpleNamespace(chat=SimpleNamespace(completions=_AsyncCompletions()))

    schema = {'title': 'demo', 'type': 'object'}
    prompt = [{'role': 'user', 'content': 'hi'}]
    assert llm.think_json(prompt, schema=schema) == '{}'
    assert asyncio.run(llm.athink(prompt)) == '{"ok": true}'
    assert asyncio.run(llm.athink_json(prompt, schema=schema)) == '{"ok": true}'
    assert llm.get_token_summary() == {
        'prompt_tokens': 30,
        'completion_tokens': 15,
        'total_tokens': 45,
        'calls': 3,
    }


def test_llm_async_stream_tolerates_usage_only_chunk(monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from bid_agent.infrastructure.llm_client import LLM_Invoke

    class _Stream:
        def __init__(self):
            self._chunks = [
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content='你'))],
                    usage=None,
                ),
                SimpleNamespace(
                    choices=[SimpleNamespace(delta=SimpleNamespace(content='好'))],
                    usage=None,
                ),
                SimpleNamespace(
                    choices=[],
                    usage=SimpleNamespace(prompt_tokens=4, completion_tokens=2, total_tokens=6),
                ),
            ]

        def __aiter__(self):
            self._iter = iter(self._chunks)
            return self

        async def __anext__(self):
            try:
                return next(self._iter)
            except StopIteration as exc:
                raise StopAsyncIteration from exc

    class _AsyncCompletions:
        async def create(self, **_kwargs):
            return _Stream()

    monkeypatch.delenv('LLM_FALLBACK_MODELS', raising=False)
    llm = LLM_Invoke(model='test-model', api_key='test-key', base_url='http://127.0.0.1:9/v1')
    llm.async_client = SimpleNamespace(chat=SimpleNamespace(completions=_AsyncCompletions()))

    async def _run():
        return await llm.athink([{'role': 'user', 'content': 'hi'}], stream=True)

    assert asyncio.run(_run()) == '你好'
    assert llm.get_token_summary()['total_tokens'] == 6
    assert llm.get_token_summary()['calls'] == 1


def test_mineru_download_retries_transient_failures(monkeypatch):
    import io
    import zipfile
    import requests
    from bid_agent.infrastructure import mineru

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('result/full.md', '# 解析结果')
    payload = buffer.getvalue()
    calls = []

    class _Response:
        def __init__(self, status_code, content=b'', text=''):
            self.status_code = status_code
            self.content = content
            self.text = text

    def fake_get(_url, timeout=None):
        assert timeout == 5
        calls.append(_url)
        if len(calls) == 1:
            raise requests.exceptions.SSLError('EOF occurred in violation of protocol')
        if len(calls) == 2:
            return _Response(502, text='bad gateway')
        return _Response(200, content=payload)

    monkeypatch.setattr(mineru.requests, 'get', fake_get)
    monkeypatch.setattr(mineru, '_request_timeout', lambda: 5)
    monkeypatch.setattr(mineru.time, 'sleep', lambda *_args: None)

    markdown = mineru._download_markdown_from_zip('https://example.invalid/result.zip', None)
    assert markdown == '# 解析结果'
    assert len(calls) == 3


def test_mineru_download_does_not_retry_client_errors(monkeypatch):
    from bid_agent.infrastructure import mineru

    calls = []

    class _Response:
        status_code = 404
        content = b''
        text = 'not found'

    def fake_get(_url, timeout=None):
        calls.append(_url)
        return _Response()

    monkeypatch.setattr(mineru.requests, 'get', fake_get)
    monkeypatch.setattr(mineru, '_request_timeout', lambda: 5)
    monkeypatch.setattr(mineru.time, 'sleep', lambda *_args: None)

    with pytest.raises(RuntimeError, match='status=404'):
        mineru._download_markdown_from_zip('https://example.invalid/result.zip', None)
    assert len(calls) == 1


def test_mineru_zip_injects_page_markers_from_content_list(monkeypatch):
    import io
    import json
    import zipfile
    from bid_agent.infrastructure import mineru

    markdown = (
        '## 附件封面\n\n'
        '认证说明：本附件为质量管理体系认证证书整理件。\n\n'
        '## 质量管理体系认证证书\n\n'
        '证书编号：CN-PAGE-002\n'
    )
    content_list = [
        {'type': 'text', 'page_idx': 0, 'text': '附件封面'},
        {'type': 'text', 'page_idx': 0, 'text': '认证说明：本附件为质量管理体系认证证书整理件。'},
        {'type': 'text', 'page_idx': 1, 'text': '质量管理体系认证证书'},
        {'type': 'text', 'page_idx': 1, 'text': '证书编号：CN-PAGE-002'},
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('result/full.md', markdown)
        archive.writestr('result/abc_content_list.json', json.dumps(content_list, ensure_ascii=False))
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: buffer.getvalue())

    result = mineru._download_markdown_from_zip('https://example.invalid/result.zip', None)

    assert '## 附件封面\n\n<!-- page:1 -->' in result
    assert '认证说明：本附件为质量管理体系认证证书整理件。' in result.split('<!-- page:2 -->')[0]
    assert '## 质量管理体系认证证书\n\n<!-- page:2 -->' in result
    assert '证书编号：CN-PAGE-002' in result.split('<!-- page:2 -->')[1]


def test_mineru_zip_reads_v2_content_list_and_applies_page_offset(monkeypatch, tmp_path):
    import io
    import json
    import zipfile
    from bid_agent.infrastructure import mineru

    markdown = '## 封面\n\n第一页\n\n## 证书\n\n证书编号：CN-V2-001\n'
    content_list_v2 = [
        [{'type': 'title', 'content': {'title_content': [{'type': 'text', 'content': '封面'}], 'level': 2}}],
        [{'type': 'paragraph', 'content': {'paragraph_content': [{'type': 'text', 'content': '证书编号：CN-V2-001'}]}}],
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('full.md', markdown)
        archive.writestr(
            'abc_content_list_v2.json',
            json.dumps(content_list_v2, ensure_ascii=False),
        )
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: buffer.getvalue())

    result = mineru._download_markdown_from_zip(
        'https://example.invalid/result.zip',
        str(tmp_path),
        page_number_offset=2,
    )

    assert '## 封面\n\n<!-- page:3 -->' in result
    assert '## 证书\n\n<!-- page:4 -->' in result
    assert (tmp_path / 'mineru_result.zip').exists()


def test_mineru_page_markers_ignore_repeated_toc_title():
    from bid_agent.infrastructure import mineru

    markdown = (
        '封面\n\n'
        '资格要求\n\n'
        '第一页正文\n\n'
        '# 资格要求\n\n'
        '第二页正文\n'
    )
    page_texts = {
        0: ['封面', '资格要求', '第一页正文'],
        1: ['资格要求', '第二页正文'],
    }
    result = mineru._inject_mineru_page_markers(markdown, page_texts)
    assert result.startswith('<!-- page:1 -->\n\n封面')
    assert result.count('<!-- page:') == 2
    head, tail = result.split('<!-- page:2 -->', 1)
    assert '第一页正文' in head
    assert '# 资格要求' in head
    assert '第二页正文' not in head
    assert '第二页正文' in tail


def test_mineru_ambiguous_single_block_page_stays_unmarked():
    from bid_agent.infrastructure import mineru

    markdown = '封面\n\n资格要求\n\n第一页正文\n\n# 资格要求\n\n第二页正文\n'
    page_texts = {
        0: ['封面'],
        1: ['资格要求'],
        2: ['资格要求', '第二页正文'],
    }
    result = mineru._inject_mineru_page_markers(markdown, page_texts)
    assert '<!-- page:2 -->' not in result
    assert '<!-- page:3 -->' in result
    head, tail = result.split('<!-- page:3 -->', 1)
    assert '第一页正文' in head
    assert '第二页正文' in tail


def test_mineru_unmatched_page_emits_unknown_page_barrier():
    from bid_agent.infrastructure import mineru

    markdown = '封面\n\n说明文字\n\n# 证书信息\n\n证书编号：ABC-123\n'
    result = mineru._inject_mineru_page_markers(
        markdown,
        {
            0: ['封面', '说明文字'],
            1: ['证书信息', '与正文无关的页脚文本'],
        },
    )
    assert '<!-- page:1 -->' in result
    assert '<!-- page:2 -->' not in result
    assert '<!-- page:unknown -->' in result
    head, tail = result.split('<!-- page:unknown -->', 1)
    assert '证书编号：ABC-123' in tail
    assert '证书编号：ABC-123' not in head


def test_mineru_partial_page_match_marks_unmatched_prefix_unknown():
    from bid_agent.infrastructure import mineru

    markdown = (
        '封面\n\n第一页正文\n\n'
        '证书编号：ABC-123\n\n'
        '第二页正文\n\n尾部说明\n'
    )
    result = mineru._inject_mineru_page_markers(
        markdown,
        {
            0: ['封面', '第一页正文'],
            1: ['证书编号 ABC-123', '第二页正文', '尾部说明'],
        },
    )
    assert '<!-- page:1 -->' in result
    assert '<!-- page:unknown -->' in result
    assert '<!-- page:2 -->' in result
    head, rest = result.split('<!-- page:unknown -->', 1)
    assert '证书编号：ABC-123' not in head
    before_page2, tail = rest.split('<!-- page:2 -->', 1)
    assert '证书编号：ABC-123' in before_page2
    assert '第二页正文' in tail
    assert '尾部说明' in tail


def test_mineru_zip_with_malformed_content_list_keeps_markdown(monkeypatch):
    import io
    import zipfile
    from bid_agent.infrastructure import mineru

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w') as archive:
        archive.writestr('full.md', '## 封面\n\n原文内容\n')
        archive.writestr('abc_content_list.json', '{bad json')
    monkeypatch.setattr(mineru, '_download_bytes', lambda _url: buffer.getvalue())

    result = mineru._download_markdown_from_zip('https://example.invalid/result.zip', None)

    assert result == '## 封面\n\n原文内容\n'
