"""Project-scoped keyword + hashed-token-vector evidence search (B10 draft).

Read paths (`search`, `evaluate_recall`) never persist index versions or vector files:
they serve from a matching ready index when available and otherwise score the
current corpus in memory with explicit ``index_stale`` / ``index_status`` flags.
Only ``rebuild_index`` (writer permission required) creates index versions.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from bid_agent.core.identity import Principal
from bid_agent.repositories import (
    asset_parsing as asset_parsing_repo,
    assets,
    bids,
    indexes,
    requirements as requirement_repo,
    workspace,
)
from bid_agent.repositories.platform import transaction
from bid_agent.repositories.workspace import check_access
from bid_agent.services import asset_parsing as asset_parsing_service, vector_index


def rebuild_index(project_id: str, user: Principal, *, notes: str = '') -> dict:
    with transaction() as conn:
        check_access(conn, project_id, user, write=True)
    corpus = _build_corpus(project_id, user)
    version = _record_index(project_id, user, corpus, notes or '工作台重建关键词与持久向量索引')
    return {'index_version': version, 'chunk_count': len(corpus['chunks']), 'vector_count': len(corpus['chunks'])}


def search(
    project_id: str,
    user: Principal,
    *,
    query: str,
    limit: int = 10,
) -> dict:
    query = (query or '').strip()
    if not query:
        raise ValueError('检索词不能为空')
    limit = max(1, min(int(limit), 50))
    # Permission boundary: must have project access.
    with transaction() as conn:
        check_access(conn, project_id, user)
    corpus = _build_corpus(project_id, user)
    index, index_stale = _resolve_read_only_index(project_id, user, corpus)
    vectors = _vectors_for_search(index, index_stale, corpus['chunks'])
    return _search_context(
        project_id,
        query=query,
        limit=limit,
        corpus=corpus,
        index=index,
        vectors=vectors,
        index_stale=index_stale,
    )


def evaluate_recall(
    project_id: str,
    user: Principal,
    *,
    cases: list[dict],
    k: int = 10,
) -> dict:
    """Evaluate Recall@K against a list of {query, relevant_ids} cases."""
    if not cases:
        raise ValueError('评测集为空')
    with transaction() as conn:
        check_access(conn, project_id, user)
    corpus = _build_corpus(project_id, user)
    index, index_stale = _resolve_read_only_index(project_id, user, corpus)
    vectors = _vectors_for_search(index, index_stale, corpus['chunks'])
    results = []
    hit_count = 0
    for case in cases:
        query = case.get('query') or ''
        relevant = {str(item) for item in (case.get('relevant_ids') or [])}
        payload = _search_context(
            project_id, query=query, limit=k, corpus=corpus, index=index,
            vectors=vectors, index_stale=index_stale,
        )
        retrieved_ids = [str(item.get('id')) for item in payload['hits']]
        found = bool(relevant & set(retrieved_ids))
        hit_count += 1 if found else 0
        results.append({
            'query': query,
            'relevant_ids': sorted(relevant),
            'retrieved_ids': retrieved_ids,
            'hit_at_k': found,
        })
    total = len(cases)
    return {
        'project_id': project_id,
        'k': k,
        'case_count': total,
        'hits': hit_count,
        'recall_at_k': round(hit_count / total, 4) if total else 0.0,
        'index_version_id': index['id'] if (index and not index_stale) else None,
        'index_stale': index_stale,
        'index_status': _index_status(index, index_stale),
        'cases': results,
    }


def _corpus_digest(chunks: list[dict]) -> str:
    canonical = json.dumps(chunks, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _record_index(project_id: str, user: Principal, corpus: dict, notes: str) -> dict:
    digest = _corpus_digest(corpus['chunks'])
    version = indexes.create_version(
        project_id,
        user,
        kind='keyword',
        corpus_stats={
            'document_count': corpus['document_count'],
            'requirement_count': corpus['requirement_count'],
            'section_count': corpus['section_count'],
            'asset_count': corpus['asset_count'],
            'chunk_count': len(corpus['chunks']),
            'content_sha256': digest,
        },
        notes=notes,
        status='ready',
    )
    vector_index.save(version['id'], corpus['chunks'])
    return version


def _index_status(index: dict | None, index_stale: bool) -> str:
    if not index:
        return 'not_built'
    return 'stale' if index_stale else 'ready'


def _resolve_read_only_index(project_id: str, user: Principal, corpus: dict) -> tuple[dict | None, bool]:
    """Read the latest ready index without writing DB rows or vector files."""
    index = indexes.latest_ready(project_id, user)
    digest = _corpus_digest(corpus['chunks'])
    stale = not index or (index.get('corpus_stats') or {}).get('content_sha256') != digest
    return index, stale


def _embed_chunk(chunk: dict) -> list[float]:
    return vector_index.embed(f"{chunk.get('title') or ''}\n{str(chunk.get('text') or '')}")


def _vectors_for_search(
    index: dict | None,
    index_stale: bool,
    chunks: list[dict],
) -> dict[str, list[float]]:
    """Load persisted vectors read-only, or embed current chunks in memory."""
    vectors: dict[str, list[float]] = {}
    if index and not index_stale:
        for item in vector_index.load(index['id']):
            if isinstance(item, dict) and item.get('id'):
                vectors[item['id']] = item.get('vector') or []
    for chunk in chunks:
        if not vectors.get(chunk['id']):
            vectors[chunk['id']] = _embed_chunk(chunk)
    return vectors


def _search_context(
    project_id: str,
    *,
    query: str,
    limit: int,
    corpus: dict,
    index: dict | None,
    vectors: dict[str, list[float]],
    index_stale: bool = False,
) -> dict:
    query = (query or '').strip()
    if not query:
        raise ValueError('检索词不能为空')
    query_vector = vector_index.embed(query)
    tokens = _tokens(query)
    scored: list[dict[str, Any]] = []
    for chunk in corpus['chunks']:
        if chunk.get('source_type') == 'enterprise_asset' and not chunk.get('usable'):
            continue
        if chunk.get('review_status') == 'rejected':
            continue
        keyword_score = _score(tokens, chunk['text'], chunk.get('title') or '')
        vector_score = vector_index.cosine(query_vector, vectors.get(chunk['id']) or [])
        if keyword_score <= 0 and vector_score < 0.2:
            continue
        score = keyword_score + (0.35 * vector_score)
        scored.append({
            **chunk,
            'score': round(score, 4),
            'vector_score': round(vector_score, 4),
            'project_id': project_id,
        })
    scored.sort(key=lambda item: (-item['score'], item.get('title') or ''))
    return {
        'project_id': project_id,
        'query': query,
        'index_version_id': index['id'] if (index and not index_stale) else None,
        'index_stale': index_stale,
        'index_status': _index_status(index, index_stale),
        'total_candidates': len(scored),
        'hits': scored[:limit],
    }


def _build_corpus(project_id: str, user: Principal) -> dict:
    documents = workspace.list_documents(project_id, user)
    chunks: list[dict] = []
    requirement_count = 0
    section_count = 0
    items_by_version = requirement_repo.list_latest_for_project(project_id, user)
    for document in documents:
        for version in document.get('versions') or []:
            version_id = version['id']
            items = [
                item for item in items_by_version.get(version_id, [])
                if item.get('review_status') != 'rejected'
            ]
            requirement_count += len(items)
            for item in items:
                text = ' '.join(
                    str(part or '')
                    for part in (
                        item.get('title'),
                        item.get('normalized_value'),
                        item.get('raw_text'),
                    )
                )
                quotes = [
                    str(ref.get('quote') or '')
                    for ref in (item.get('source_refs') or [])
                    if ref.get('quote')
                ]
                body = text + '\n' + '\n'.join(quotes)
                chunks.append({
                    'id': f"req:{item['id']}",
                    'source_type': 'requirement',
                    'source_id': item['id'],
                    'title': item.get('title') or item.get('field_key') or '要求',
                    'text': body,
                    'document_version_id': version_id,
                    'review_status': item.get('review_status'),
                })

    # Only the latest bid version's sections are current evidence; older bid
    # versions would otherwise mix superseded draft commitments into search.
    for section in bids.list_recent_sections(project_id, user, version_limit=1):
        section_count += 1
        body = str(section.get('body_markdown') or '')
        title = section.get('title') or '章节'
        chunks.append({
            'id': f"sec:{section['id']}",
            'source_type': 'bid_section',
            'source_id': section['id'],
            'title': title,
            'text': f'{title}\n{body}',
            'bid_version_id': section['bid_version_id'],
        })

    linked_assets = assets.list_for_project(project_id, user, usable_only=False)
    for asset in linked_assets:
        latest = asset.get('latest_version')
        parsed = asset_parsing_repo.get_parse(latest['id']) if latest else None
        if parsed:
            confirmed = asset_parsing_repo.list_confirmed_fields(latest['id'])
            chunks.extend(
                asset_parsing_service.build_asset_chunks(asset, latest, parsed['result'], confirmed)
            )
            continue
        chunks.append({
            'id': f"asset:{asset['id']}",
            'source_type': 'enterprise_asset',
            'source_id': asset['id'],
            'asset_id': asset['id'],
            'asset_version_id': latest['id'] if latest else None,
            'asset_version': latest.get('version') if latest else None,
            'source_kind': 'metadata',
            'title': asset.get('title') or '资产',
            'text': ' '.join(
                str(part or '')
                for part in (
                    asset.get('title'),
                    asset.get('subject_name'),
                    asset.get('certificate_no'),
                    asset.get('issuer'),
                    ' '.join(asset.get('tags') or []),
                )
            ),
            'quote': '',
            'page': None,
            'section_path': [],
            'usable': bool(asset.get('usable')),
        })

    return {
        'document_count': len(documents),
        'requirement_count': requirement_count,
        'section_count': section_count,
        'asset_count': len(linked_assets),
        'chunks': chunks,
    }


_RETRIEVAL_STOP_BIGRAMS = {
    '提供', '要求', '投标', '文件', '进行', '相关', '具有', '具备', '应当',
    '必须', '不得', '符合', '以及', '或者', '以上', '以下', '满足', '有效',
    '招标', '采购', '项目', '本次', '按照', '根据', '同时', '其中', '并且',
    '投标人', '投标文件', '招标文件', '招标人', '采购人',
}


def _tokens(text: str) -> list[str]:
    """Tokenize mixed Chinese/ASCII text into words + Chinese 2/3-grams.

    The previous implementation treated a whole Chinese sentence as one token,
    so a long requirement ("提供功能截图证明") could never match a shorter
    asset passage.  Bigrams/trigrams keep lexical matching usable without an
    external tokenizer; common boilerplate bigrams are filtered out.
    """
    raw_parts = re.findall(r'[\u4e00-\u9fff]{2,}|[A-Za-z0-9]{2,}', text or '')
    candidates: list[str] = []
    for part in raw_parts:
        if re.match(r'[\u4e00-\u9fff]', part):
            if len(part) <= 4:
                candidates.append(part)
            else:
                candidates.append(part)
                candidates.extend(part[i:i + 2] for i in range(len(part) - 1))
                candidates.extend(part[i:i + 3] for i in range(0, len(part) - 2, 2))
        else:
            candidates.append(part)
    unique: list[str] = []
    seen: set[str] = set()
    for part in candidates:
        key = part.lower()
        if not key or key in seen or key in _RETRIEVAL_STOP_BIGRAMS:
            continue
        seen.add(key)
        unique.append(key)
    # Keep long specific terms first, then bigrams, bounded for scoring cost.
    unique.sort(key=len, reverse=True)
    return unique[:48]


def _score(tokens: list[str], text: str, title: str) -> float:
    blob = f'{title}\n{text}'.lower()
    if not tokens or not blob.strip():
        return 0.0
    hits = 0.0
    for token in tokens:
        if token in blob:
            hits += 1.0
            if token in (title or '').lower():
                hits += 0.5
    return hits / max(len(tokens), 1)
