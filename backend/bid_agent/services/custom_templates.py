"""User-uploaded DOCX shells used as export templates."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from bid_agent.core.settings import STORAGE_DIR
from bid_agent.infrastructure.export_templates import TEMPLATE_VERSION

_LOCK = threading.RLock()
_OVERRIDE: Path | None = None


def _path() -> Path:
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'custom_templates.json')


def list_custom() -> list[dict]:
    return [
        {
            'id': item['id'],
            'label': item['label'],
            'description': item.get('description') or '上传的 Word 模板',
            'template_version': TEMPLATE_VERSION,
            'dark_bid': False,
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
                'include_toc': True,
                'include_page_numbers': True,
                'include_matrix_appendix': True,
                'include_missing_appendix': True,
                'section_keys': None,
                'section_key_prefixes': (),
                'dark_bid': False,
                'source_key': item['object_key'],
                'template_version': TEMPLATE_VERSION,
            }
    return None


def register(*, template_id: str, label: str, object_key: str, file_name: str) -> dict:
    with _LOCK:
        return _register(template_id=template_id, label=label, object_key=object_key, file_name=file_name)


def _register(*, template_id: str, label: str, object_key: str, file_name: str) -> dict:
    items = [item for item in _load() if item['id'] != template_id]
    items.append({
        'id': template_id,
        'label': label.strip() or file_name,
        'description': f'上传模板 {file_name}',
        'object_key': object_key,
        'file_name': file_name,
    })
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding='utf-8')
    temporary.replace(path)
    found = get_custom(template_id)
    return found or {}


def _load() -> list[dict]:
    path = _path()
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    return payload if isinstance(payload, list) else []
