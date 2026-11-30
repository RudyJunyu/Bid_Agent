"""Background requirement refine so a long model call does not hold the HTTP request."""
from __future__ import annotations

import json
import threading
from pathlib import Path

from bid_agent.core.identity import Principal
from bid_agent.core.settings import STORAGE_DIR
from bid_agent.services.requirement_extract import extract_and_store

_LOCK = threading.Lock()
_OVERRIDE: Path | None = None


def _dir() -> Path:
    return _OVERRIDE or (STORAGE_DIR / 'data' / 'refine_status')


def _path(version_id: str) -> Path:
    safe = ''.join(ch for ch in version_id if ch.isalnum() or ch in {'_', '-'})
    return _dir() / f'{safe}.json'


def read(version_id: str) -> dict | None:
    path = _path(version_id)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def start(version_id: str, project_id: str, job_id: str, parsed: dict, user: Principal,
          *, llm_vendor: str | None, llm_model: str | None) -> dict:
    record = {'status': 'running', 'document_version_id': version_id, 'error': ''}
    _write(version_id, record)
    thread = threading.Thread(
        target=_run,
        kwargs={
            'version_id': version_id,
            'project_id': project_id,
            'job_id': job_id,
            'parsed': parsed,
            'user': user,
            'llm_vendor': llm_vendor,
            'llm_model': llm_model,
        },
        daemon=True,
        name=f'refine-{version_id}',
    )
    thread.start()
    return record


def _run(**kwargs) -> None:
    version_id = kwargs['version_id']
    try:
        items, extractor_version = extract_and_store(
            kwargs['project_id'],
            version_id,
            kwargs['job_id'],
            kwargs['parsed'],
            kwargs['user'],
            use_llm=True,
            llm_vendor=kwargs['llm_vendor'],
            llm_model=kwargs['llm_model'],
        )
        _write(version_id, {
            'status': 'succeeded',
            'document_version_id': version_id,
            'extractor_version': extractor_version,
            'item_count': len(items),
            'error': '',
        })
    except Exception as exc:  # noqa: BLE001
        _write(version_id, {
            'status': 'failed',
            'document_version_id': version_id,
            'error': str(exc)[:500],
        })


def _write(version_id: str, payload: dict) -> None:
    path = _path(version_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.json.tmp')
    with _LOCK:
        temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
        temporary.replace(path)
