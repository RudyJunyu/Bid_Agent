"""Regressions for #9-B: LLM model fallback policy, stream usage accounting, prefilter/model defaults.

All API keys and model calls below use local preset mocks — no network calls in unit tests.
"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from bid_agent.core.model_config import resolve_llm_api_key, resolve_prefilter_model
from bid_agent.infrastructure.llm_client import LLM_Invoke
from bid_agent.services import analysis_workflow, requirement_llm_refine
from bid_agent.services.analysis_workflow import _run_structured_job_async


class FakeStatusError(Exception):
    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code


class _SyncStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __iter__(self):
        return iter(self._chunks)


class _AsyncStream:
    def __init__(self, chunks):
        self._chunks = list(chunks)

    def __aiter__(self):
        self._it = iter(self._chunks)
        return self

    async def __anext__(self):
        try:
            return next(self._it)
        except StopIteration as exc:
            raise StopAsyncIteration from exc


def _chunk(text: str | None = None, usage: tuple[int, int, int] | None = None):
    choices = [SimpleNamespace(delta=SimpleNamespace(content=text))] if text is not None else []
    u = None
    if usage is not None:
        u = SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1], total_tokens=usage[2])
    return SimpleNamespace(choices=choices, usage=u)


def _response(text: str, usage: tuple[int, int, int] = (3, 2, 5)):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=usage[0], completion_tokens=usage[1], total_tokens=usage[2]),
    )


def _make_llm(monkeypatch, *, models_env: str = 'fb-model'):
    monkeypatch.setenv('LLM_FALLBACK_MODELS', models_env)
    monkeypatch.setenv('LLM_LOG_CONTENT', 'false')
    return LLM_Invoke(model='primary-model', api_key='preset-test-key', base_url='http://127.0.0.1:9/v1')


def test_sync_stream_fallback_and_stream_options_include_usage(monkeypatch, capsys):
    llm = _make_llm(monkeypatch)
    seen_models = []

    class FakeCompletions:
        def create(self, **kwargs):
            seen_models.append((kwargs['model'], kwargs.get('stream_options')))
            if kwargs['model'] == 'primary-model':
                raise FakeStatusError(503, 'model overloaded')
            return _SyncStream([_chunk('答'), _chunk('案'), _chunk(None, (7, 4, 11))])

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    assert llm.think([{'role': 'user', 'content': 'hi'}], stream=True) == '答案'
    assert seen_models == [
        ('primary-model', {'include_usage': True}),
        ('fb-model', {'include_usage': True}),
    ]
    assert llm.get_token_summary() == {'prompt_tokens': 7, 'completion_tokens': 4, 'total_tokens': 11, 'calls': 1}
    assert capsys.readouterr().out == ''  # LLM_LOG_CONTENT=false: nothing printed to stdout


def test_auth_401_never_falls_back_or_retries(monkeypatch):
    llm = _make_llm(monkeypatch)
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs['model'])
            raise FakeStatusError(401, 'Invalid API key')

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    with pytest.raises(FakeStatusError):
        llm.think([{'role': 'user', 'content': 'hi'}], stream=False)
    assert calls == ['primary-model']


def test_generic_400_does_not_trigger_model_fallback(monkeypatch):
    llm = _make_llm(monkeypatch)
    calls = []

    class FakeCompletions:
        def create(self, **kwargs):
            calls.append(kwargs['model'])
            raise FakeStatusError(400, 'invalid temperature parameter')

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    with pytest.raises(FakeStatusError):
        llm.think([{'role': 'user', 'content': 'hi'}], stream=False)
    assert calls == ['primary-model']


def test_stream_options_rejected_retries_same_model_without_stream_options(monkeypatch):
    llm = _make_llm(monkeypatch)
    seen = []

    class FakeCompletions:
        def create(self, **kwargs):
            seen.append((kwargs['model'], 'stream_options' in kwargs))
            if 'stream_options' in kwargs:
                raise FakeStatusError(400, "Parameter 'stream_options' is not supported")
            return _SyncStream([_chunk('ok'), _chunk(None, (2, 1, 3))])

    llm.client = SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions()))
    assert llm.think([{'role': 'user', 'content': 'hi'}], stream=True) == 'ok'
    assert seen == [('primary-model', True), ('primary-model', False)]


def test_async_stream_fallback_astream_and_last_not_sum_usage(monkeypatch):
    llm = _make_llm(monkeypatch)
    async_calls = []

    class FakeAsyncCompletions:
        async def create(self, **kwargs):
            async_calls.append(kwargs['model'])
            if kwargs['model'] == 'primary-model':
                raise TimeoutError('connection timed out before first byte')
            return _AsyncStream([
                _chunk('一', (2, 1, 3)),      # vendor includes cumulative usage on multiple chunks
                _chunk('二', (2, 3, 5)),      # final cumulative usage must win (not sum 4/4/8)
            ])

    llm.async_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeAsyncCompletions()))

    async def run():
        collected = [piece async for piece in llm.astream([{'role': 'user', 'content': 'hi'}])]
        return ''.join(collected)

    assert asyncio.run(run()) == '一二'
    # astream used fallback once; calls counted once, tokens equal last usage only.
    assert llm.get_token_summary() == {'prompt_tokens': 2, 'completion_tokens': 3, 'total_tokens': 5, 'calls': 1}
    assert async_calls == ['primary-model', 'fb-model']


def test_async_think_stream_fallback(monkeypatch):
    llm = _make_llm(monkeypatch)

    class FakeAsyncCompletions:
        async def create(self, **kwargs):
            if kwargs['model'] == 'primary-model':
                raise FakeStatusError(404, 'Model not found')
            return _AsyncStream([_chunk('a'), _chunk('b'), _chunk(None, (1, 2, 3))])

    llm.async_client = SimpleNamespace(chat=SimpleNamespace(completions=FakeAsyncCompletions()))
    assert asyncio.run(llm.athink([{'role': 'user', 'content': 'hi'}], stream=True)) == 'ab'
    assert llm.get_token_summary() == {'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 3, 'calls': 1}


def test_run_structured_job_auth_error_raises_without_plain_retry():
    calls = []

    class FakeLLM:
        async def athink_json(self, messages, schema):
            raise FakeStatusError(401, 'bad key')

        async def athink(self, messages, stream=False):
            calls.append('athink')
            return '{"a": 1}'

    with pytest.raises(FakeStatusError):
        asyncio.run(_run_structured_job_async(FakeLLM(), 'business_content', [{'role': 'user', 'content': 'x'}], {}))
    assert calls == []


def test_run_structured_job_format_error_falls_back_to_plain(monkeypatch):
    # Use a real parser-friendly field by monkeypatching parse_structured_json / structured_to_markdown.
    monkeypatch.setattr(analysis_workflow, 'parse_structured_json', lambda raw: {'items': raw})
    monkeypatch.setattr(analysis_workflow, 'structured_to_markdown', lambda field, data: f'# {field}\n{data}')
    calls = []

    class FakeLLM:
        async def athink_json(self, messages, schema):
            raise FakeStatusError(400, 'response_format json_schema is not supported by this model')

        async def athink(self, messages, stream=False):
            calls.append('plain')
            return '{"items": 1}'

    md, data = asyncio.run(_run_structured_job_async(FakeLLM(), 'business_content', [{'role': 'user', 'content': 'x'}], {}))
    assert md.startswith('# business_content')
    assert calls == ['plain']


def test_refine_llm_auth_error_not_retried_via_think_json():
    calls = []

    class FakeLLM:
        def think(self, messages, temperature=0, stream=False):
            raise FakeStatusError(401, 'Invalid API key')

        def think_json(self, messages, schema, temperature=0):
            calls.append('think_json')
            return '{}'

    with pytest.raises(FakeStatusError):
        requirement_llm_refine.refine_requirements_with_llm(
            project_id='p', document_version_id='v', job_id=None,
            parsed={'sections': [{'title': '投标人须知', 'level': 2, 'content': '投标人须具备独立法人资格并满足项目履约能力要求，具体内容详见第二章详细规定说明。' * 5}]},
            rule_items=[],
            llm=FakeLLM(),
        )
    assert calls == []


def test_prefilter_model_and_key_do_not_mix_vendors(monkeypatch):
    monkeypatch.delenv('BID_QUAL_PREFILTER_MODEL_ID', raising=False)
    monkeypatch.delenv('BID_QUAL_PREFILTER_BASE_URL', raising=False)
    monkeypatch.setenv('LLM_MODEL_ID', 'Qwen/Qwen3-8B')
    monkeypatch.setenv('LLM_BASE_URL', 'https://api.siliconflow.cn/v1')
    monkeypatch.setenv('LLM_API_KEY', 'preset-sf-key')
    monkeypatch.setenv('DEEPSEEK_API_KEY', 'preset-ds-key')

    assert resolve_prefilter_model('deepseek', 'Qwen/Qwen3-8B', None) != 'Qwen/Qwen3-8B'
    ds_llm = analysis_workflow._build_lightweight_prefilter_llm('deepseek')
    assert ds_llm.model == 'deepseek-flash'
    assert ds_llm.client.api_key == 'preset-ds-key'
    assert 'deepseek.com' in str(ds_llm.client.base_url)
    assert resolve_llm_api_key('deepseek') == 'preset-ds-key'

    # Explicit BID_QUAL_PREFILTER_MODEL_ID for siliconflow is honored.
    monkeypatch.setenv('BID_QUAL_PREFILTER_MODEL_ID', 'Qwen/Qwen3-8B')
    sf_llm = analysis_workflow._build_lightweight_prefilter_llm('siliconflow')
    assert sf_llm.model == 'Qwen/Qwen3-8B'


def test_prefilter_failure_reports_on_error(monkeypatch):
    monkeypatch.setattr(analysis_workflow, 'qualification_prefilter_enabled', lambda: True)

    async def broken_prefilter(*_args, **_kwargs):
        raise RuntimeError('preset upstream outage')

    monkeypatch.setattr(analysis_workflow, 'prefilter_qualification_sections', broken_prefilter)
    errors: list[str] = []
    hits = asyncio.run(
        analysis_workflow._run_qualification_prefilter_async([], 'siliconflow', on_error=errors.append)
    )
    assert hits == []
    assert len(errors) == 1 and '预筛未生效' in errors[0]


def test_model_not_exist_400_triggers_fallback_like_siliconflow(monkeypatch):
    """SiliconFlow returns HTTP 400 code=20012 for unknown models — must still fall back."""
    from bid_agent.infrastructure.llm_client import is_model_fallback_error

    msg = "Error code: 400 - {'code': 20012, 'message': 'Model does not exist. Please check it carefully.', 'data': None}"
    assert is_model_fallback_error(FakeStatusError(400, msg)) is True
    assert is_model_fallback_error(FakeStatusError(400, 'Error: Model is private')) is True
    assert is_model_fallback_error(FakeStatusError(400, 'invalid temperature parameter')) is False
