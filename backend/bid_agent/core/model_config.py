# 这个脚本负责管理前端模型名称和真实大模型接口名称的对应关系。
# -*- coding: utf-8 -*-
import os
from typing import Dict


LLM_VENDOR_OPTIONS: Dict[str, str] = {
    "deepseek": "DeepSeek",
    "siliconflow": "硅基流动",
}


LLM_VENDOR_BASE_URLS: Dict[str, str] = {
    "deepseek": "https://api.deepseek.com",
    "siliconflow": "https://api.siliconflow.cn/v1",
}


SILICONFLOW_MODEL_OPTIONS: Dict[str, str] = {
    "DeepSeek V4.1 Flash": "deepseek-ai/DeepSeek-V4.1-Flash",
    "DeepSeek-V4-Pro": "deepseek-ai/DeepSeek-V4-Pro",
    "Kimi-K2.6 (Pro)": "Pro/moonshotai/Kimi-K2.6",
    "GLM-5.1 (Pro)": "Pro/zai-org/GLM-5.1",
    "MiniMax-M2.5": "MiniMaxAI/MiniMax-M2.5",
    "GLM-4.7 (Pro)": "Pro/zai-org/GLM-4.7",
    "DeepSeek-R1 (Pro)": "deepseek-ai/DeepSeek-R1",
    "Qwen3.6-35B-A3B": "Qwen/Qwen3.6-35B-A3B",
    "Qwen3-8B (轻量)": "Qwen/Qwen3-8B",
    "GLM-4-9B-Chat (轻量)": "THUDM/glm-4-9b-chat",
    "DeepSeek-R1-Distill-Qwen-7B (轻量)": "deepseek-ai/DeepSeek-R1-Distill-Qwen-7B",
    "Kimi-K2-Instruct (轻量)": "moonshotai/Kimi-K2-Instruct",
}


DEEPSEEK_MODEL_OPTIONS: Dict[str, str] = {
    # 官方接口 ID。deepseek-flash 当前对应 DeepSeek-V4.1-Flash。
    "DeepSeek V4.1 Flash": "deepseek-flash",
}


_VENDOR_MODELS: Dict[str, Dict[str, str]] = {
    "deepseek": DEEPSEEK_MODEL_OPTIONS,
    "siliconflow": SILICONFLOW_MODEL_OPTIONS,
}


def resolve_llm_model(vendor: str, model_name: str) -> str:
    """Resolve UI model display name to provider API model id."""
    options = _VENDOR_MODELS.get(vendor)
    if options is None:
        supported = ", ".join(LLM_VENDOR_OPTIONS)
        raise ValueError(f"Unsupported LLM vendor: {vendor}. Supported: {supported}")

    if model_name in options:
        return options[model_name]

    if model_name in options.values():
        return model_name

    supported = ", ".join(options)
    raise ValueError(f"Unsupported {vendor} model: {model_name}. Supported: {supported}")


def resolve_llm_base_url(vendor: str) -> str:
    """Resolve provider API base URL."""
    if vendor not in LLM_VENDOR_BASE_URLS:
        supported = ", ".join(LLM_VENDOR_BASE_URLS)
        raise ValueError(f"Unsupported LLM vendor: {vendor}. Supported: {supported}")
    return LLM_VENDOR_BASE_URLS[vendor]


def resolve_llm_selection(
    vendor: str,
    model_name: str,
) -> tuple[str, str]:
    """Resolve per-request configuration without changing process environment."""
    resolved_model = resolve_llm_model(vendor, model_name)
    base_url = resolve_llm_base_url(vendor)

    return resolved_model, base_url


def infer_llm_vendor(base_url: str | None = None) -> str | None:
    """Infer vendor key from explicit base_url or the configured ``LLM_BASE_URL``."""
    url = str(base_url if base_url is not None else os.getenv('LLM_BASE_URL', '')).lower()
    if 'siliconflow' in url:
        return 'siliconflow'
    if 'deepseek.com' in url:
        return 'deepseek'
    return None


def resolve_llm_api_key(vendor: str | None = None, base_url: str | None = None) -> str:
    """Resolve API key for a vendor/base_url.

    Vendor-specific environment variables (``LLM_DEEPSEEK_API_KEY`` / ``DEEPSEEK_API_KEY``,
    ``LLM_SILICONFLOW_API_KEY`` / ``SILICONFLOW_API_KEY``) take precedence when targeting that
    vendor's endpoint; ``LLM_API_KEY`` is the shared fallback. Never mixes vendor keys silently
    when a vendor-specific key is configured.
    """
    url = str(base_url if base_url is not None else os.getenv('LLM_BASE_URL', '')).lower()
    resolved_vendor = vendor
    if not resolved_vendor:
        if 'siliconflow' in url:
            resolved_vendor = 'siliconflow'
        elif 'deepseek.com' in url:
            resolved_vendor = 'deepseek'
    candidates: list[str] = []
    if resolved_vendor in LLM_VENDOR_OPTIONS:
        candidates.extend([
            f'LLM_{resolved_vendor.upper()}_API_KEY',
            f'{resolved_vendor.upper()}_API_KEY',
        ])
    candidates.append('LLM_API_KEY')
    for name in candidates:
        value = os.getenv(name, '').strip()
        if value:
            return value
    return ''


def model_belongs_to_vendor(vendor: str, model: str) -> bool:
    options = _VENDOR_MODELS.get(vendor)
    if not options or not model:
        return False
    if model in options or model in options.values():
        return True
    model_l = model.lower()
    if vendor == 'deepseek':
        return 'deepseek' in model_l and '/' not in model
    if vendor == 'siliconflow':
        return '/' in model
    return False


def resolve_prefilter_model(
    vendor: str | None,
    configured_model: str | None = None,
    requested_model: str | None = None,
) -> str:
    """Pick a prefilter model that matches the target vendor's endpoint.

    Prevents pairing a SiliconFlow model id like ``Qwen/Qwen3-8B`` with a DeepSeek official
    base_url (guaranteed 404), while honoring explicit ``BID_QUAL_PREFILTER_MODEL_ID``.
    """
    configured = (configured_model or '').strip()
    if vendor not in _VENDOR_MODELS:
        return (
            configured
            or requested_model
            or os.getenv('LLM_MODEL_ID', '').strip()
            or 'Qwen/Qwen3-8B'
        )
    if configured and model_belongs_to_vendor(vendor, configured):
        options = _VENDOR_MODELS[vendor]
        return options.get(configured, configured)
    if requested_model:
        try:
            return resolve_llm_model(vendor, requested_model)
        except ValueError:
            if model_belongs_to_vendor(vendor, requested_model):
                return requested_model
    env_model = os.getenv('LLM_MODEL_ID', '').strip()
    if env_model and model_belongs_to_vendor(vendor, env_model):
        return env_model
    return next(iter(_VENDOR_MODELS[vendor].values()))


def default_llm_choice() -> tuple[str | None, str]:
    """Return ``(vendor_or_None, display_or_model_id)`` from environment config."""
    vendor = infer_llm_vendor()
    model = (
        os.getenv('LLM_MODEL_ID')
        or os.getenv('LLM_MODEL_DISPLAY_NAME')
        or 'DeepSeek V4.1 Flash'
    )
    return vendor, model
