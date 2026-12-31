"""User-uploaded DOCX shells used as export templates."""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path

from bid_agent.core.settings import STORAGE_DIR
from bid_agent.infrastructure.export_templates import TEMPLATE_VERSION

_LOCK = threading.RLock()
_OVERRIDE: Path | None = None

_DEVIATION_CATEGORIES = (
    'qualification', 'commercial', 'pricing', 'technical', 'rejection',
)
_BOOL_OPTIONS = (
    'include_toc',
    'include_page_numbers',
    'include_matrix_appendix',
    'include_missing_appendix',
    'include_deviation_tables',
    'include_scoring_index',
    'scoring_index_scoped',
    'keep_template_body',
)


def _path() -> Path:
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'custom_templates.json')


def _template_flags(item: dict) -> dict:
    """Resolve template flags from stored overrides with full/dark-safe defaults."""
    dark = bool(item.get('dark_bid', False))
    bool_defaults = {
        'include_toc': True,
        'include_page_numbers': True,
        'include_matrix_appendix': not dark,
        'include_missing_appendix': True,
        'include_deviation_tables': not dark,
        'include_scoring_index': not dark,
        'scoring_index_scoped': False,
        'keep_template_body': False,
    }
    flags: dict = {
        key: (bool(item[key]) if item.get(key) is not None else default)
        for key, default in bool_defaults.items()
    }
    matrix_categories = item.get('matrix_categories')
    section_keys = item.get('section_keys')
    deviation_categories = item.get('deviation_categories')
    flags.update({
        'section_keys': set(section_keys) if section_keys else None,
        'section_key_prefixes': tuple(item.get('section_key_prefixes') or ()),
        'matrix_categories': set(matrix_categories) if matrix_categories else None,
        'deviation_categories': (
            tuple(deviation_categories)
            if deviation_categories is not None
            else _DEVIATION_CATEGORIES
        ),
        'dark_bid': dark,
    })
    return flags


def _clean_str_list(value, *, allowed: set[str] | None = None) -> list[str] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple, set)):
        raise ValueError('模板选项列表格式无效')
    result = []
    for entry in value:
        text = str(entry or '').strip()
        if not text:
            continue
        if allowed is not None and text not in allowed:
            raise ValueError(f'模板选项包含不支持的分类：{text}')
        if text not in result:
            result.append(text)
    return result


def list_custom() -> list[dict]:
    return [
        {
            'id': item['id'],
            'label': item['label'],
            'description': item.get('description') or '上传的 Word 模板',
            'template_version': TEMPLATE_VERSION,
            'dark_bid': bool(item.get('dark_bid')),
            'custom': True,
        }
        for item in _load()
    ]


def get_custom(template_id: str) -> dict | None:
    for item in _load():
        if item['id'] == template_id:
            return {
                'id': item['id'],
                'label': item['label'],
                'description': item.get('description') or '上传的 Word 模板',
                **_template_flags(item),
                'source_key': item['object_key'],
                'template_version': TEMPLATE_VERSION,
            }
    return None


def register(
    *,
    template_id: str,
    label: str,
    object_key: str,
    file_name: str,
    dark_bid: bool = False,
    options: dict | None = None,
) -> dict:
    with _LOCK:
        return _register(
            template_id=template_id,
            label=label,
            object_key=object_key,
            file_name=file_name,
            dark_bid=dark_bid,
            options=options,
        )


def _register(
    *,
    template_id: str,
    label: str,
    object_key: str,
    file_name: str,
    dark_bid: bool = False,
    options: dict | None = None,
) -> dict:
    options = options or {}
    entry = {
        'id': template_id,
        'label': label.strip() or file_name,
        'description': f'上传模板 {file_name}',
        'object_key': object_key,
        'file_name': file_name,
        'dark_bid': bool(dark_bid),
    }
    for key in _BOOL_OPTIONS:
        if options.get(key) is not None:
            entry[key] = bool(options[key])
    deviation_categories = _clean_str_list(
        options.get('deviation_categories'), allowed=set(_DEVIATION_CATEGORIES),
    )
    if deviation_categories is not None:
        entry['deviation_categories'] = deviation_categories
    matrix_categories = _clean_str_list(options.get('matrix_categories'))
    if matrix_categories is not None:
        entry['matrix_categories'] = matrix_categories
    section_keys = _clean_str_list(options.get('section_keys'))
    if section_keys is not None:
        entry['section_keys'] = section_keys

    with _LOCK:
        items = [item for item in _load() if item['id'] != template_id]
        items.append(entry)
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix='.custom-tpl-', suffix='.tmp', dir=str(path.parent))
        try:
            with os.fdopen(descriptor, 'w', encoding='utf-8') as handle:
                handle.write(json.dumps(items, ensure_ascii=False, indent=2))
            os.replace(temporary, path)
        finally:
            Path(temporary).unlink(missing_ok=True)
    return get_custom(template_id) or {}


def _load() -> list[dict]:
    path = _path()
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    return payload if isinstance(payload, list) else []
