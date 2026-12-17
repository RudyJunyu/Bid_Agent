"""Canonical scoring requirements derived from parsed scoring tables.

Scoring items extracted deterministically from a parsed scoring table
(``scoring_table.scoring_items_from_blocks``) are promoted to first-class
scoring requirements so that outline planning, response matrix, section
generation and gap analysis share one identity per scoring item. Each item
keeps its own ``field_key`` (group + title digest), so equal titles in
different packages never collapse into a single requirement.
"""
from __future__ import annotations

import hashlib
import re

from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.services.scoring_table import scoring_items_from_blocks


def load_parsed_blocks(document_version_id: str | None, user) -> list[dict]:
    """Return the latest succeeded parse job's blocks, or an empty list."""
    if not document_version_id:
        return []
    try:
        job = jobs.latest_version_job(document_version_id, user, kind='parse')
        if not job or job.get('status') != 'succeeded':
            return []
        parsed = jobs.get_result(job['id'], user)
        return list(parsed.get('blocks') or [])
    except Exception:  # noqa: BLE001 - callers degrade to requirement-only paths
        return []


def scoring_field_key(entry: dict) -> str:
    """Stable per-document identity for one parsed scoring item."""
    group = re.sub(r'\s+', '', entry.get('group') or '') or 'default'
    title = re.sub(r'\s+', '', entry.get('title') or '')
    digest = hashlib.sha1(f'{group}|{title}'.encode('utf-8')).hexdigest()[:10]
    return f'score:{group}:{digest}'


def scoring_display_title(entry: dict, multi_group: bool) -> str:
    title = (entry.get('title') or '').strip()
    group = (entry.get('group') or '').strip()
    if multi_group and group:
        return f'{title}（{group}）'
    return title


def _format_score(score) -> str | None:
    if score is None:
        return None
    value = float(score)
    number = int(value) if value.is_integer() else round(value, 2)
    return f'{number}分'


def build_scoring_payloads(entries: list[dict]) -> list[dict]:
    """Convert parsed scoring entries into requirement_items payloads."""
    entries = [entry for entry in (entries or []) if entry.get('title')]
    if not entries:
        return []
    multi_group = len({entry.get('group') for entry in entries if entry.get('group')}) > 1
    payloads: list[dict] = []
    for entry in entries:
        source = entry.get('source') or {}
        title = scoring_display_title(entry, multi_group)
        criteria = (entry.get('criteria_raw') or '').strip()
        page = source.get('page')
        try:
            page = int(page) if page is not None and int(page) > 0 else None
        except (TypeError, ValueError):
            page = None
        refs = []
        if source.get('block_id') or source.get('section_path') or page:
            refs.append({
                'block_id': source.get('block_id'),
                'section_index': None,
                'section_path': [str(part) for part in (source.get('section_path') or [])],
                'page': page,
                'quote': f'{entry.get("title")}：{criteria[:200]}'[:240],
            })
        payloads.append({
            'category': 'scoring',
            'field_key': scoring_field_key(entry),
            'title': title,
            'raw_text': criteria or entry.get('title') or '',
            'normalized_value': _format_score(entry.get('max_score')),
            'confidence': 0.9,
            'review_status': 'draft',
            'source_refs': refs,
        })
    return payloads


def merge_scoring_items(items: list[dict], entries: list[dict]) -> list[dict]:
    """Replace extractor ``category=scoring`` rows with parsed-table scoring rows.

    When no scoring table is parsed the original items are returned unchanged
    (requirement-extractor scoring items remain the fallback).
    """
    if not entries:
        return items
    non_scoring = [item for item in items if item.get('category') != 'scoring']
    return non_scoring + build_scoring_payloads(entries)


def _signature(item: dict) -> tuple:
    return (
        item.get('field_key'),
        item.get('title'),
        item.get('normalized_value'),
        item.get('raw_text'),
    )


def _norm_title(text: str | None) -> str:
    return re.sub(r'\s+', '', text or '')


def _find_human_match(payload: dict, human_items: list[dict], assigned: set[str]) -> dict | None:
    for item in human_items:
        if item['id'] in assigned:
            continue
        if item.get('field_key') and item.get('field_key') == payload.get('field_key'):
            return item
    title = _norm_title(payload.get('title'))
    exact = [
        item for item in human_items
        if item['id'] not in assigned and _norm_title(item.get('title')) == title
    ]
    if len(exact) == 1:
        return exact[0]
    return None


def sync_scoring_requirements(
    *,
    project_id: str,
    document_version_id: str,
    user,
    job_id: str | None = None,
    parsed_blocks: list[dict] | None = None,
) -> list[dict] | None:
    """Ensure persisted requirements carry canonical scoring items when a table exists.

    Returns the refreshed requirement list when a sync ran, or ``None`` when
    there is no parsed scoring table (or no requirement baseline to merge
    into). Idempotent: skips writes when persisted scoring items already match
    the parsed table, preserving ``updated_at`` ordering. Human-reviewed
    scoring items are preserved (matched by ``field_key`` or exact title) and
    never overwritten with fresh drafts.
    """
    blocks = parsed_blocks if parsed_blocks is not None else load_parsed_blocks(document_version_id, user)
    if not blocks:
        return None
    entries = scoring_items_from_blocks(blocks)
    if not entries:
        return None
    extractor = requirement_repo.latest_extractor_version(document_version_id, user)
    if not extractor:
        return None
    existing = requirement_repo.list_for_version(
        document_version_id, user, extractor_version=extractor,
    )
    if not existing:
        return None
    payloads = build_scoring_payloads(entries)
    expected_sigs = {_signature(payload) for payload in payloads}
    draft_items = [
        item for item in existing
        if item.get('category') == 'scoring' and item.get('review_status') == 'draft'
    ]
    human_items = [
        item for item in existing
        if item.get('category') == 'scoring'
        and item.get('review_status') in {'confirmed', 'rejected', 'conflict'}
    ]
    stale_draft = any(_signature(item) not in expected_sigs for item in draft_items)
    assigned_human: set[str] = set()
    unmatched_payloads: list[dict] = []
    for payload in payloads:
        human = _find_human_match(payload, human_items, assigned_human)
        if human:
            assigned_human.add(human['id'])
            continue
        unmatched_payloads.append(payload)
    draft_sigs = {_signature(item) for item in draft_items}
    missing_payloads = [payload for payload in unmatched_payloads if _signature(payload) not in draft_sigs]
    if not missing_payloads and not stale_draft:
        return None
    merged = (
        [item for item in existing if item.get('category') != 'scoring']
        + human_items
        + unmatched_payloads
    )
    saved = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=document_version_id,
        job_id=job_id,
        items=merged,
        user=user,
        extractor_version=extractor,
    )
    return saved