"""Persistent hashed vector index stored beside the project data directory."""
from __future__ import annotations

import json
import math
import re
import zlib
from pathlib import Path

from bid_agent.core.settings import STORAGE_DIR

DIM = 64
_TOKEN = re.compile(r'[\u4e00-\u9fff]{2}|[A-Za-z0-9]{2,}')


def directory() -> Path:
    return STORAGE_DIR / 'data' / 'vectors'


def embed(text: str) -> list[float]:
    vector = [0.0] * DIM
    tokens = _TOKEN.findall((text or '').lower())
    if not tokens:
        tokens = [char for char in (text or '') if not char.isspace()][:80]
    for token in tokens:
        vector[zlib.crc32(token.encode('utf-8')) % DIM] += 1.0
    norm = math.sqrt(sum(value * value for value in vector)) or 1.0
    return [value / norm for value in vector]


def save(index_id: str, chunks: list[dict]) -> Path:
    path = directory() / f'{_safe(index_id)}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for chunk in chunks:
        text = str(chunk.get('text') or '')
        records.append({
            'id': chunk.get('id'),
            'title': chunk.get('title') or '',
            'source_type': chunk.get('source_type'),
            'source_id': chunk.get('source_id'),
            'document_version_id': chunk.get('document_version_id'),
            'text': text[:2000],
            'vector': embed(f"{chunk.get('title') or ''}\n{text}"),
        })
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps({'records': records}, ensure_ascii=False), encoding='utf-8')
    temporary.replace(path)
    return path


def load(index_id: str) -> list[dict]:
    path = directory() / f'{_safe(index_id)}.json'
    if not path.is_file():
        return []
    try:
        payload = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return []
    records = payload.get('records') if isinstance(payload, dict) else None
    return records if isinstance(records, list) else []


def cosine(left: list[float], right: list[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return sum(a * b for a, b in zip(left, right))


def _safe(index_id: str) -> str:
    return ''.join(char for char in index_id if char.isalnum() or char in {'_', '-'})
