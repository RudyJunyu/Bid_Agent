"""Applicability guards for enterprise assets used as proof.

An enterprise asset must not satisfy a requirement from another package, a
different product model or a different authorizing subject.  Guards sit in front
of proof matching in the response matrix, evidence-constrained section drafting
and the offline quality evaluator.

Only explicit conflicts block a match: assets without scope/model/subject
metadata stay "unknown" and remain usable so legacy records keep working.
"""
from __future__ import annotations

import json
import re
from typing import Any

from bid_agent.core.package_scope import (
    SCOPE_GENERAL,
    SCOPE_MULTI,
    SCOPE_SINGLE,
    is_general_scope_text,
    normalize_package_token,
    package_tokens,
    parse_text_scope,
)

_PACKAGE_METADATA_KEYS = (
    'package_scope',
    'package_scopes',
    'applicable_packages',
    'applicable_package',
    'packages',
    'package',
)
_GENERAL_METADATA_VALUES = {
    'general', 'all', 'all_packages', '通用', '所有包', '全部包', '各包', '不区分包号', '不分包',
}
_MODEL_METADATA_KEYS = (
    'model', 'models', 'product_model', 'product_models', 'specification_model',
    'applicable_models', 'device_model',
)
_SUBJECT_METADATA_KEYS = (
    'authorizer', 'manufacturer', 'brand', 'principal', 'organization', 'org', 'vendor',
)

_EXPLICIT_MODEL_RE = re.compile(
    r'(?:规格型号|产品型号|设备型号|型号)\s*(?:为|是|[:：])?\s*'
    r'([A-Za-z0-9][A-Za-z0-9._\-/]{1,})'
)
_MODEL_TOKEN_RE = re.compile(
    r'(?<![0-9A-Za-z._\-/])(?=[0-9A-Za-z._\-/]*[A-Za-z])(?=[0-9A-Za-z._\-/]*\d)'
    r'[0-9A-Za-z][0-9A-Za-z._\-/]{2,}(?![0-9A-Za-z._\-/])'
)
_MODEL_EXCLUDE_RE = re.compile(
    r'^(?:ISO|GB|GBT|IEC|IEEE|JBT|YDT|GAT|CNAS|CMA|CCC|3C|CE|FCC|ROHS|UL|'
    r'ITSS|CMMI\d*|PMP|20\d{2}|19\d{2})',
    re.IGNORECASE,
)
_VALUE_UNIT_RE = re.compile(
    r'^\d+(?:\.\d+)?(?:GHz|MHz|kHz|Hz|mm|cm|dm|km|kg|mg|ms|GB|MB|TB|KB|'
    r'Mbps|Gbps|Kbps|fps|px|W|V|A|mAh|Wh|℃|%|年|月|日|天|小时|分钟|秒)$',
    re.IGNORECASE,
)

_AUTHORIZATION_TEXT_RE = re.compile(
    r'授权书|授权函|原厂授权|厂家授权|制造商授权|授权委托书'
)
_ORG_NAME_RE = re.compile(
    r'[\u4e00-\u9fffA-Za-z0-9]{1,23}'
    r'(?:股份有限公司|有限责任公司|有限公司|集团公司|公司|集团|研究院|研究所|厂)'
)
_ORG_CUT_TOKENS = (
    '须提供', '提供', '出具', '取得', '针对本项目', '本项目', '针对',
    '投标人', '供应商', '采购人', '招标人', '生产厂家', '制造商', '原厂', '厂家',
    '须', '应', '需', '应当', '必须', '由', '经', '的', '授权', '加盖公章',
    '：', ':', '（', '(', '、', '，', ',',
)
_GENERIC_SUBJECTS = {
    '公司', '集团', '厂', '厂家', '生产厂', '生产厂家', '原厂', '制造商',
    '投标人', '供应商', '采购人', '招标人', '我方', '本单位', '授权',
}


def _asset_metadata(asset: dict) -> dict:
    value = asset.get('metadata')
    if isinstance(value, dict):
        return value
    raw = asset.get('metadata_json')
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _asset_tags(asset: dict) -> list[str]:
    value = asset.get('tags')
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if item]
    raw = asset.get('tags_json')
    if isinstance(raw, (list, tuple)):
        return [str(item) for item in raw if item]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        if isinstance(parsed, list):
            return [str(item) for item in parsed if item]
    return []


def _parse_scope_value(value: Any) -> tuple[list[str], bool]:
    """Return ``(package tokens, is_general)`` for a metadata value."""
    if value is None:
        return [], False
    if isinstance(value, bool):
        return [], value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return [f'第{int(value)}包'], False
    if isinstance(value, dict):
        if value.get('general') or str(value.get('scope') or '').lower() in {'general', 'all'}:
            return [], True
        for key in ('packages', 'package', 'package_scope', 'values'):
            if key in value:
                return _parse_scope_value(value.get(key))
        return [], False
    if isinstance(value, (list, tuple, set)):
        tokens: list[str] = []
        general = False
        for entry in value:
            entry_tokens, entry_general = _parse_scope_value(entry)
            tokens.extend(entry_tokens)
            general = general or entry_general
        return tokens, general
    text = str(value).strip()
    if not text:
        return [], False
    if text.lower() in _GENERAL_METADATA_VALUES:
        return [], True
    tokens = package_tokens(text)
    if not tokens:
        normalized = normalize_package_token(text)
        if normalized is not None:
            tokens = [normalized]
    if not tokens and is_general_scope_text(text):
        return [], True
    return tokens, False


def asset_scope_info(asset: dict) -> dict:
    """Package scope declared by an asset (metadata first, then title text)."""
    metadata = _asset_metadata(asset)
    declared_tokens: list[str] = []
    declared_general = False
    for key in _PACKAGE_METADATA_KEYS:
        if key not in metadata:
            continue
        tokens, general = _parse_scope_value(metadata.get(key))
        declared_tokens.extend(tokens)
        declared_general = declared_general or general
    source = 'metadata'
    if not declared_tokens and not declared_general:
        source = 'title'
        for tag in _asset_tags(asset):
            tokens, general = _parse_scope_value(tag)
            declared_tokens.extend(tokens)
            declared_general = declared_general or general
        title = str(asset.get('title') or '')
        if title:
            parsed = parse_text_scope(title)
            if parsed.get('scope') in {SCOPE_SINGLE, SCOPE_MULTI}:
                declared_tokens.extend(parsed.get('packages') or [])
            elif parsed.get('scope') == SCOPE_GENERAL:
                declared_general = True
    tokens = list(dict.fromkeys(token for token in declared_tokens if token))
    if tokens:
        return {
            'scope': SCOPE_SINGLE if len(tokens) == 1 else SCOPE_MULTI,
            'package': tokens[0] if len(tokens) == 1 else None,
            'packages': tokens,
            'source': source,
        }
    if declared_general:
        return {
            'scope': SCOPE_GENERAL,
            'package': None,
            'packages': [],
            'source': source,
        }
    return {'scope': 'unknown', 'package': None, 'packages': [], 'source': 'unknown'}


def _model_tokens(text: str) -> list[str]:
    raw = str(text or '')
    candidates: list[str] = []
    candidates.extend(_EXPLICIT_MODEL_RE.findall(raw))
    candidates.extend(_MODEL_TOKEN_RE.findall(raw))
    models: list[str] = []
    for candidate in candidates:
        token = candidate.strip('._-/').upper()
        if len(token) < 3 or _MODEL_EXCLUDE_RE.match(token) or _VALUE_UNIT_RE.match(token):
            continue
        if token not in models:
            models.append(token)
    return models


def _stringify_values(value: Any) -> str:
    if value is None:
        return ''
    if isinstance(value, (list, tuple, set)):
        return ' '.join(_stringify_values(entry) for entry in value)
    if isinstance(value, dict):
        return ' '.join(_stringify_values(entry) for entry in value.values())
    return str(value)


def requirement_model_tokens(text: str) -> list[str]:
    return _model_tokens(text)


def asset_model_tokens(asset: dict) -> list[str]:
    metadata = _asset_metadata(asset)
    parts: list[str] = []
    for key in _MODEL_METADATA_KEYS:
        if key in metadata:
            parts.append(_stringify_values(metadata.get(key)))
    parts.append(str(asset.get('title') or ''))
    models: list[str] = []
    for part in parts:
        for model in _model_tokens(part):
            if model not in models:
                models.append(model)
    return models


def _org_names(text: Any) -> list[str]:
    raw = str(text or '')
    names: list[str] = []
    for match in _ORG_NAME_RE.finditer(raw):
        name = match.group(0)
        name = re.sub(
            r'^第[0-9零〇一二两三四五六七八九十百]+(?:包件|标包|标段|包)', '', name,
        )
        cut_at = -1
        for token in _ORG_CUT_TOKENS:
            index = name.rfind(token)
            if index >= 0:
                cut_at = max(cut_at, index + len(token))
        if cut_at > 0:
            name = name[cut_at:]
        name = re.sub(r'\s+', '', name)
        if len(name) < 2 or name in _GENERIC_SUBJECTS:
            continue
        if name not in names:
            names.append(name)
    return names


def requirement_subject_tokens(text: str) -> list[str]:
    if not _AUTHORIZATION_TEXT_RE.search(str(text or '')):
        return []
    return _org_names(text)


def asset_subject_tokens(asset: dict) -> list[str]:
    metadata = _asset_metadata(asset)
    parts: list[Any] = [asset.get('issuer'), asset.get('subject_name'), asset.get('title')]
    for key in _SUBJECT_METADATA_KEYS:
        if key in metadata:
            parts.append(metadata.get(key))
    names: list[str] = []
    for part in parts:
        for name in _org_names(_stringify_values(part)):
            if name not in names:
                names.append(name)
    return names


def _subjects_overlap(required: list[str], asset: list[str]) -> bool:
    for left in required:
        for right in asset:
            if left == right:
                return True
            if len(left) >= 2 and left in right:
                return True
            if len(right) >= 2 and right in left:
                return True
    return False


def asset_applicability(
    asset: dict,
    *,
    requirement_text: str = '',
    scope_info: dict | None = None,
) -> dict:
    """Check package / product-model / authorizer conflicts for one asset.

    Returns ``{'applicable': bool, 'reason': str, 'detail': str}``.  ``reason``
    is one of ``package_scope_mismatch``, ``product_model_mismatch``,
    ``authorization_subject_mismatch`` or an empty string when applicable.
    """
    text = str(requirement_text or '')
    info = dict(scope_info or {})
    if not info:
        info = parse_text_scope(text)
    scope_value = str(info.get('scope') or 'unknown')
    required_packages = {str(item) for item in info.get('packages') or [] if item}
    if scope_value in {SCOPE_SINGLE, SCOPE_MULTI} and required_packages:
        asset_scope = asset_scope_info(asset)
        asset_packages = {str(item) for item in asset_scope.get('packages') or [] if item}
        if (
            asset_scope.get('scope') in {SCOPE_SINGLE, SCOPE_MULTI}
            and asset_packages
            and not (asset_packages & required_packages)
        ):
            return {
                'applicable': False,
                'reason': 'package_scope_mismatch',
                'detail': f'资产适用包号 {sorted(asset_packages)} 与要求包号 {sorted(required_packages)} 不一致',
            }

    required_models = set(requirement_model_tokens(text))
    asset_models = set(asset_model_tokens(asset))
    if required_models and asset_models and not (required_models & asset_models):
        return {
            'applicable': False,
            'reason': 'product_model_mismatch',
            'detail': f'资产型号 {sorted(asset_models)} 与要求型号 {sorted(required_models)} 不一致',
        }

    if _AUTHORIZATION_TEXT_RE.search(text):
        required_subjects = requirement_subject_tokens(text)
        asset_subjects = asset_subject_tokens(asset)
        if required_subjects and asset_subjects and not _subjects_overlap(required_subjects, asset_subjects):
            return {
                'applicable': False,
                'reason': 'authorization_subject_mismatch',
                'detail': f'资产授权主体 {asset_subjects} 与要求主体 {required_subjects} 不一致',
            }
    return {'applicable': True, 'reason': '', 'detail': ''}