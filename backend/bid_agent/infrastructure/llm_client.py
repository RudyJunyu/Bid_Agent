# -*- coding: utf-8 -*-
"""LLM client helpers for synchronous and asynchronous OpenAI-compatible calls."""

import asyncio
import logging
import os
from typing import Any, Dict, List, Optional, Sequence

from bid_agent.core import settings  # Load the project environment once.
from bid_agent.core.model_config import resolve_llm_api_key
from bid_agent.infrastructure.json_repair import JsonRepairError, repair_json
from openai import AsyncOpenAI, OpenAI

logger = logging.getLogger(__name__)


def _safe_print(*args, **kwargs) -> None:
    try:
        print(*args, **kwargs)
    except Exception:
        pass


def _log_model_content(content: str, *, end: str | None = None, flush: bool = False) -> None:
    """Model output may contain bid secrets; emit it only for explicit local debugging."""
    if not settings.env_bool('LLM_LOG_CONTENT'):
        return
    kwargs = {'flush': flush}
    if end is not None:
        kwargs['end'] = end
    _safe_print(content, **kwargs)


def _fallback_models(primary: str | None) -> list[str]:
    raw = os.getenv('LLM_FALLBACK_MODELS', '').strip()
    models: list[str] = []
    if primary:
        models.append(primary)
    for item in raw.split(','):
        name = item.strip()
        if name and name not in models:
            models.append(name)
    return models


def llm_status_code(exc: Exception) -> int | None:
    code = getattr(exc, 'status_code', None)
    if isinstance(code, int):
        return code
    response = getattr(exc, 'response', None)
    code = getattr(response, 'status_code', None)
    return code if isinstance(code, int) else None


def is_auth_error(exc: Exception) -> bool:
    """Authentication/permission errors must never be retried or hidden by model fallback."""
    if llm_status_code(exc) in (401, 403):
        return True
    return type(exc).__name__ in ('AuthenticationError', 'PermissionDeniedError')


def is_response_format_error(exc: Exception) -> bool:
    """Whether the error indicates response_format/json_schema/stream_options unsupported."""
    if is_auth_error(exc):
        return False
    status = llm_status_code(exc)
    msg = (str(exc) or '').lower()
    keywords = (
        'response_format', 'response format', 'json_schema', 'json schema',
        'structured output', 'response_schema', 'stream_options', 'include_usage',
    )
    if status in (400, 404, 422):
        return any(k in msg for k in keywords)
    if status is None:
        return any(k in msg for k in ('json_schema', 'json schema', 'response_format', 'response format')) and any(
            k in msg for k in ('support', 'not', 'unsupported', 'invalid', 'unavailable')
        )
    return False


def is_transient_llm_error(exc: Exception) -> bool:
    """Timeout, rate-limit, connection or server 5xx error eligible for retry/fallback."""
    if is_auth_error(exc):
        return False
    status = llm_status_code(exc)
    if status is not None:
        return status in (408, 409, 425, 429) or status >= 500
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    if type(exc).__name__ in (
        'APIConnectionError', 'APITimeoutError', 'ReadTimeout', 'ConnectTimeout',
        'ConnectError', 'ReadError', 'WriteError', 'RemoteProtocolError',
    ):
        return True
    lowered = (str(exc) or '').lower()
    return any(t in lowered for t in (
        'timed out', 'timeout', 'connection reset', 'connection error',
        'connection aborted', 'eof occurred',
    ))


_MODEL_SPECIFIC_KEYWORDS = (
    'model does not exist', 'model not found', 'model is not found', 'invalid model',
    'model unavailable', 'model is unavailable', 'model is private', 'model not supported',
    'no permission to use model', 'model access denied', 'no access to model',
    '模型不存在', '模型未开通', '模型不可用', '模型权限', '没有权限使用模型',
)


def _is_model_specific_error(exc: Exception) -> bool:
    msg = (str(exc) or '').lower()
    return any(k in msg for k in _MODEL_SPECIFIC_KEYWORDS)


def is_model_fallback_error(exc: Exception) -> bool:
    """Whether trying another model on the same account makes sense.

    Excludes 401/403 (key invalid for whole endpoint) and generic 400 parameter errors
    (identical bad payload would fail on every model). Model-specific 400s (e.g. SiliconFlow
    returns HTTP 400 code=20012 'Model does not exist' / 'Model is private') DO trigger fallback.
    """
    if is_auth_error(exc):
        return False
    status = llm_status_code(exc)
    if status == 400 and not (is_response_format_error(exc) or _is_model_specific_error(exc)):
        return False
    if status is not None and status in (401, 403, 413):
        return False
    return is_transient_llm_error(exc) or is_response_format_error(exc) or status in (400, 404)


def should_fallback_plain_json(exc: Exception) -> bool:
    """Whether a failed json_schema call should retry via plain chat JSON prompt."""
    return is_response_format_error(exc) or is_transient_llm_error(exc) or isinstance(exc, AttributeError)


def _is_stream_options_rejection(exc: Exception) -> bool:
    status = llm_status_code(exc)
    if is_auth_error(exc) or status not in (None, 400, 404, 422):
        return False
    msg = (str(exc) or '').lower()
    return 'stream_options' in msg or 'include_usage' in msg


def _stream_usage_tuple(chunk: Any):
    usage = getattr(chunk, 'usage', None)
    if not usage:
        return None
    return (
        int(getattr(usage, 'prompt_tokens', 0) or 0),
        int(getattr(usage, 'completion_tokens', 0) or 0),
        int(getattr(usage, 'total_tokens', 0) or 0),
    )


class LLM_Invoke:
    def __init__(
        self,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: Optional[int] = None,
        enable_deep_thinking: bool = False,
    ):
        self.model = model or os.getenv("LLM_MODEL_ID")
        base_url = base_url or os.getenv("LLM_BASE_URL")
        api_key = api_key or resolve_llm_api_key(base_url=base_url)
        self.timeout = timeout or int(os.getenv("LLM_TIMEOUT", "120"))
        self.enable_deep_thinking = enable_deep_thinking
        self._token_usage = {
            'prompt_tokens': 0,
            'completion_tokens': 0,
            'total_tokens': 0,
            'calls': 0,
        }
        self._models = _fallback_models(self.model)
        self._last_used_model = self.model

        if not all([self.model, api_key, base_url]):
            raise ValueError(
                "请先配置 LLM_MODEL_ID、LLM_API_KEY、LLM_BASE_URL。"
                "可以复制 .env.example 为 .env 后填写。"
            )

        self.client = OpenAI(api_key=api_key, base_url=base_url, timeout=self.timeout)
        self.async_client = AsyncOpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=self.timeout,
        )

    def get_token_summary(self) -> Dict[str, int]:
        return dict(self._token_usage)

    def reset_token_summary(self) -> None:
        for key in self._token_usage:
            self._token_usage[key] = 0

    def _log_usage_line(self, prompt: int, completion: int, total: int, *, model: str | None = None) -> None:
        # Log via logging (INFO) instead of stdout so CLI NDJSON/JSON stdout stays clean.
        logger.info(
            '[llm usage] model=%s prompt=%s completion=%s total=%s calls=%s',
            model or self.model, prompt, completion, total, self._token_usage['calls'],
        )

    def _record_usage(self, response: Any, *, model: str | None = None) -> None:
        """Record one non-stream response usage; calls += 1 once per response."""
        usage = getattr(response, 'usage', None)
        prompt = int(getattr(usage, 'prompt_tokens', 0) or 0) if usage else 0
        completion = int(getattr(usage, 'completion_tokens', 0) or 0) if usage else 0
        total = int(getattr(usage, 'total_tokens', 0) or 0) if usage else 0
        self._token_usage['prompt_tokens'] += prompt
        self._token_usage['completion_tokens'] += completion
        self._token_usage['total_tokens'] += total
        self._token_usage['calls'] += 1
        self._log_usage_line(prompt, completion, total, model=model)

    def _record_stream_usage(self, last_usage: tuple | None, *, model: str | None = None) -> None:
        """Record one stream request using the LAST non-null usage chunk.

        Never sums usage across chunks (vendors that include cumulative usage on multiple
        chunks would otherwise multiply token counts), and counts the API call once.
        """
        prompt, completion, total = last_usage if last_usage else (0, 0, 0)
        self._token_usage['prompt_tokens'] += prompt
        self._token_usage['completion_tokens'] += completion
        self._token_usage['total_tokens'] += total
        self._token_usage['calls'] += 1
        self._log_usage_line(prompt, completion, total, model=model)

    def think(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0,
        stream: bool = True,
    ) -> str:
        """Call the model synchronously; stdout content logging is explicitly opt-in."""
        logger.debug('[model call] model=%s stream=%s', self.model, stream)
        if not stream:
            response = self._create_with_fallback(messages, temperature, stream=False)
            content = response.choices[0].message.content or ""
            _log_model_content(content)
            return content

        response = self._create_with_fallback(messages, temperature, stream=True)
        used_model = self._last_used_model
        chunks: List[str] = []
        last_usage = None
        try:
            for chunk in response:
                usage_tuple = _stream_usage_tuple(chunk)
                if usage_tuple is not None:
                    last_usage = usage_tuple
                choices = getattr(chunk, 'choices', None) or []
                if not choices:
                    continue
                content = choices[0].delta.content or ""
                _log_model_content(content, end="", flush=True)
                chunks.append(content)
        finally:
            self._record_stream_usage(last_usage, model=used_model)
        _log_model_content("")
        return "".join(chunks)

    def collect_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0,
        *,
        allow_llm_repair: bool = True,
    ) -> Any:
        """Chat then parse/repair JSON. Prefer plain JSON over json_schema for vendor stability."""
        content = self.think(messages, temperature=temperature, stream=False)

        def repair_fn(prompt: str) -> str:
            return self.think(
                [{'role': 'user', 'content': prompt}],
                temperature=0,
                stream=False,
            )

        try:
            return repair_json(
                content,
                repair_chat_fn=repair_fn if allow_llm_repair else None,
                max_llm_attempts=1 if allow_llm_repair else 0,
            )
        except JsonRepairError as exc:
            raise ValueError(f'LLM 未返回可解析 JSON：{exc}') from exc

    def think_json(
        self,
        messages: List[Dict[str, str]],
        schema: Dict[str, object],
        temperature: float = 0,
    ) -> str:
        """Call the model with JSON Schema response format when supported."""
        logger.debug('[model json call] model=%s', self.model)
        response = self._create_with_fallback(
            messages, temperature, stream=False,
            response_format=_json_schema_response_format(schema),
        )
        return response.choices[0].message.content or ""

    async def athink(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0,
        stream: bool = False,
    ) -> str:
        """Call the model asynchronously; stdout content logging is explicitly opt-in."""
        logger.debug('[async model call] model=%s stream=%s', self.model, stream)
        if stream:
            response = await self._acreate_with_fallback(messages, temperature, stream=True)
            used_model = self._last_used_model
            chunks: List[str] = []
            last_usage = None
            try:
                async for chunk in response:
                    usage_tuple = _stream_usage_tuple(chunk)
                    if usage_tuple is not None:
                        last_usage = usage_tuple
                    choices = getattr(chunk, 'choices', None) or []
                    if not choices:
                        continue
                    content = choices[0].delta.content or ""
                    _log_model_content(content, end="", flush=True)
                    chunks.append(content)
            finally:
                self._record_stream_usage(last_usage, model=used_model)
            _log_model_content("")
            return "".join(chunks)

        response = await self._acreate_with_fallback(messages, temperature, stream=False)
        return response.choices[0].message.content or ""

    async def athink_json(
        self,
        messages: List[Dict[str, str]],
        schema: Dict[str, object],
        temperature: float = 0,
    ) -> str:
        """Call the model asynchronously with JSON Schema response format."""
        logger.debug('[async model json call] model=%s', self.model)
        response = await self._acreate_with_fallback(
            messages, temperature, stream=False,
            response_format=_json_schema_response_format(schema),
        )
        return response.choices[0].message.content or ""

    async def astream(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0,
    ):
        """Yield streamed text chunks from one chat completion (with model fallback at connect time)."""
        logger.debug('[async stream model call] model=%s', self.model)
        response = await self._acreate_with_fallback(messages, temperature, stream=True)
        used_model = self._last_used_model
        last_usage = None
        try:
            async for chunk in response:
                usage_tuple = _stream_usage_tuple(chunk)
                if usage_tuple is not None:
                    last_usage = usage_tuple
                choices = getattr(chunk, 'choices', None) or []
                if not choices:
                    continue
                content = choices[0].delta.content or ""
                if content:
                    _log_model_content(content, end="", flush=True)
                    yield content
        finally:
            self._record_stream_usage(last_usage, model=used_model)
        _log_model_content("")

    async def think_many(
        self,
        messages_batch: Sequence[List[Dict[str, str]]],
        temperature: float = 0,
        max_concurrency: Optional[int] = None,
        stream: bool = False,
    ) -> List[str]:
        """Run multiple independent prompts concurrently and keep result order."""
        concurrency = max_concurrency or int(os.getenv("LLM_MAX_CONCURRENCY", "2"))
        semaphore = asyncio.Semaphore(concurrency)

        async def run_one(messages: List[Dict[str, str]]) -> str:
            async with semaphore:
                return await self.athink(messages, temperature=temperature, stream=stream)

        return await asyncio.gather(*(run_one(messages) for messages in messages_batch))

    def think_many_sync(
        self,
        messages_batch: Sequence[List[Dict[str, str]]],
        temperature: float = 0,
        max_concurrency: Optional[int] = None,
        stream: bool = False,
    ) -> List[str]:
        """Synchronous wrapper around think_many for scripts without an event loop."""
        return asyncio.run(
            self.think_many(
                messages_batch,
                temperature=temperature,
                max_concurrency=max_concurrency,
                stream=stream,
            )
        )

    def _completion_kwargs(
        self,
        messages: List[Dict[str, str]],
        temperature: float,
        *,
        model: str | None = None,
    ) -> Dict[str, object]:
        effective_model = model or self.model
        kwargs: Dict[str, object] = {
            "model": effective_model,
            "messages": self._prepare_messages(messages, model=effective_model),
            "temperature": temperature,
        }
        extra_body = self._deep_thinking_extra_body(model=effective_model)
        if extra_body:
            kwargs["extra_body"] = extra_body
        return kwargs

    def _create_with_fallback(
        self,
        messages: List[Dict[str, str]],
        temperature: float,
        *,
        stream: bool,
        response_format: Dict[str, object] | None = None,
    ):
        """Create a chat completion with model fallback at request creation time.

        For streams, fallback happens only while establishing the HTTP stream (before any
        content chunk is yielded), never mid-stream so tokens are never duplicated/mixed.
        Non-fallback-eligible errors (401/403, generic 400) raise immediately.
        """
        errors: list[str] = []
        models = self._models or [self.model]
        for idx, model in enumerate(models):
            kwargs = self._completion_kwargs(messages, temperature, model=model)
            if response_format is not None:
                kwargs["response_format"] = response_format
            if stream:
                kwargs["stream"] = True
                kwargs["stream_options"] = {"include_usage": True}
            try:
                if stream:
                    try:
                        response = self.client.chat.completions.create(**kwargs)
                    except Exception as exc:  # noqa: BLE001 - retry same model without stream_options if rejected
                        if not _is_stream_options_rejection(exc):
                            raise
                        logger.warning('LLM endpoint rejected stream_options; retrying without include_usage')
                        kwargs.pop('stream_options', None)
                        response = self.client.chat.completions.create(**kwargs)
                else:
                    response = self.client.chat.completions.create(**kwargs)
                    self._record_usage(response, model=model)
                self._last_used_model = model
                if model != self.model:
                    logger.info('[model fallback] used=%s', model)
                return response
            except Exception as exc:  # noqa: BLE001 - try next fallback model only when eligible
                errors.append(f'{model}: {type(exc).__name__}(status={llm_status_code(exc)})')
                if not is_model_fallback_error(exc) or idx >= len(models) - 1:
                    raise
                logger.warning('LLM model %s failed (%s), trying next fallback model', model, type(exc).__name__)
        raise RuntimeError('全部 LLM 模型调用失败：' + '; '.join(errors))

    async def _acreate_with_fallback(
        self,
        messages: List[Dict[str, str]],
        temperature: float,
        *,
        stream: bool,
        response_format: Dict[str, object] | None = None,
    ):
        """Async counterpart of ``_create_with_fallback`` (used by athink / athink_json / astream)."""
        errors: list[str] = []
        models = self._models or [self.model]
        for idx, model in enumerate(models):
            kwargs = self._completion_kwargs(messages, temperature, model=model)
            if response_format is not None:
                kwargs["response_format"] = response_format
            if stream:
                kwargs["stream"] = True
                kwargs["stream_options"] = {"include_usage": True}
            try:
                if stream:
                    try:
                        response = await self.async_client.chat.completions.create(**kwargs)
                    except Exception as exc:  # noqa: BLE001 - strip stream_options on provider rejection
                        if not _is_stream_options_rejection(exc):
                            raise
                        logger.warning('LLM endpoint rejected stream_options; retrying without include_usage')
                        kwargs.pop('stream_options', None)
                        response = await self.async_client.chat.completions.create(**kwargs)
                else:
                    response = await self.async_client.chat.completions.create(**kwargs)
                    self._record_usage(response, model=model)
                self._last_used_model = model
                if model != self.model:
                    logger.info('[model fallback] used=%s', model)
                return response
            except Exception as exc:  # noqa: BLE001 - try next fallback model only when eligible
                errors.append(f'{model}: {type(exc).__name__}(status={llm_status_code(exc)})')
                if not is_model_fallback_error(exc) or idx >= len(models) - 1:
                    raise
                logger.warning('LLM model %s failed (%s), trying next fallback model', model, type(exc).__name__)
        raise RuntimeError('全部 LLM 模型调用失败：' + '; '.join(errors))

    def _prepare_messages(self, messages: List[Dict[str, str]], *, model: str | None = None) -> List[Dict[str, str]]:
        if not self._supports_deep_thinking(model=model):
            return messages

        thinking_instruction = (
            "请开启深度思考模式。先在内部充分分析招标文件上下文、评分规则、"
            "显性和隐性要求，再输出最终结果。最终回复只保留用户要求的内容，"
            "不要输出思考过程。"
        )
        prepared = [dict(message) for message in messages]
        for message in prepared:
            if message.get("role") == "system":
                message["content"] = f"{message.get('content', '')}\n\n{thinking_instruction}"
                return prepared
        return [{"role": "system", "content": thinking_instruction}, *prepared]

    def _deep_thinking_extra_body(self, *, model: str | None = None) -> Dict[str, object]:
        if not self._supports_deep_thinking(model=model):
            return {}
        model_name = (model or self.model or "").lower()
        if "qwen" in model_name:
            return {"enable_thinking": True}
        return {}

    def _supports_deep_thinking(self, *, model: str | None = None) -> bool:
        if not self.enable_deep_thinking:
            return False
        model_name = (model or self.model or "").lower()
        return "qwen" in model_name or "deepseek-r1" in model_name


def _json_schema_response_format(schema: Dict[str, object]) -> Dict[str, object]:
    name = str(schema.get("title") or "bid_structured_extraction")
    safe_name = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in name)[:64]
    return {
        "type": "json_schema",
        "json_schema": {
            "name": safe_name or "bid_structured_extraction",
            "schema": schema,
            "strict": True,
        },
    }
