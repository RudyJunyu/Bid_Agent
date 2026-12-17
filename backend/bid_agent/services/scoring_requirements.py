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
import json
import re

from bid_agent.repositories import jobs, requirements as requirement_repo
from bid_agent.services.score_coverage import format_score as _shared_format_score
from bid_agent.services.scoring_table import scoring_items_from_blocks

_GROUP_SUFFIX_RE = re.compile(r'（\s*第\s*[0-9一二三四五六七八九十]+\s*包\s*）$')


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
    return _shared_format_score(score) or None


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
            'review_note': '',
            'source_refs': refs,
        })
    return payloads


def _norm_title(text: str | None) -> str:
    return re.sub(r'\s+', '', text or '')


def _base_title(text: str | None) -> str:
    return _GROUP_SUFFIX_RE.sub('', _norm_title(text))


def _legacy_covered_by_payload(draft: dict, payloads: list[dict]) -> bool:
    """Whether an existing draft is already represented by a parsed payload."""
    field_key = draft.get('field_key') or ''
    if field_key.startswith('score:'):
        return any(field_key == payload.get('field_key') for payload in payloads)
    title = _norm_title(draft.get('title'))
    if len(title) < 2:
        return False
    for payload in payloads:
        payload_title = _norm_title(payload.get('title'))
        if not payload_title:
            continue
        if title == payload_title or title == _base_title(payload_title):
            return True
    return False


def merge_scoring_items(items: list[dict], entries: list[dict]) -> list[dict]:
    """Replace extractor ``category=scoring`` rows with parsed-table scoring rows.

    When no scoring table is parsed the original items are returned unchanged
    (requirement-extractor scoring items remain the fallback). Candidates that
    are not clearly covered by a parsed table item are retained with
    ``review_status=conflict`` so a partially parsed table never silently
    discards an existing scoring requirement.
    """
    if not entries:
        return items
    payloads = build_scoring_payloads(entries)
    non_scoring = [item for item in items if item.get('category') != 'scoring']
    preserved: list[dict] = []
    for item in items:
        if item.get('category') != 'scoring':
            continue
        if item.get('review_status') in {'confirmed', 'rejected', 'conflict'}:
            preserved.append(dict(item))
            continue
        if _legacy_covered_by_payload(item, payloads):
            continue
        kept = dict(item)
        kept['review_status'] = 'conflict'
        kept['review_note'] = kept.get('review_note') or '最新评分表未覆盖该评分项，已保留原记录待人工核对'
        preserved.append(kept)
    return non_scoring + payloads + preserved


def resolve_extraction_items(
    *,
    new_items: list[dict],
    entries: list[dict],
    existing: list[dict] | None = None,
    protected_ids: set[str] | None = None,
) -> list[dict]:
    """Merge a fresh extraction run with existing persisted scoring candidates.

    Re-extraction uses the same canonical resolution rules as outline/matrix
    sync: existing human-reviewed scoring items are kept, canonical drafts are
    refreshed in place, and old scoring candidates not covered by the new
    result are preserved as ``conflict`` (待人工核对) instead of being deleted.
    """
    existing = existing or []
    protected = set(protected_ids or ())
    non_scoring_new = [item for item in new_items if item.get('category') != 'scoring']
    new_scoring = [item for item in new_items if item.get('category') == 'scoring']
    existing_scoring = [item for item in existing if item.get('category') == 'scoring']

    if entries:
        payloads = build_scoring_payloads(entries)
        if existing:
            resolved_existing, _ = resolve_scoring_items(
                existing, payloads, protected_ids=protected,
            )
            scoring_candidates = [
                item for item in resolved_existing if item.get('category') == 'scoring'
            ]
        else:
            scoring_candidates = [dict(payload) for payload in payloads]
        keys = {
            item.get('field_key') for item in scoring_candidates if item.get('field_key')
        }
        titles = {
            _norm_title(item.get('title')) for item in scoring_candidates
            if _norm_title(item.get('title'))
        }
        extras: list[dict] = []
        for item in new_scoring:
            if _legacy_covered_by_payload(item, payloads):
                continue
            key = item.get('field_key')
            title = _norm_title(item.get('title'))
            if (key and key in keys) or (title and title in titles):
                continue
            kept = dict(item)
            if kept.get('review_status') not in {'confirmed', 'rejected'}:
                kept['review_status'] = 'conflict'
                kept['review_note'] = kept.get('review_note') or '本次抽取结果未覆盖该评分项，已保留待人工核对'
            extras.append(kept)
            if key:
                keys.add(key)
            if title:
                titles.add(title)
        return non_scoring_new + scoring_candidates + extras

    if not existing_scoring:
        return list(new_items)
    human_items = [
        item for item in existing_scoring
        if item.get('review_status') in {'confirmed', 'rejected', 'conflict'}
    ]
    human_keys = {item.get('field_key') for item in human_items if item.get('field_key')}
    human_titles = {
        _norm_title(item.get('title')) for item in human_items if _norm_title(item.get('title'))
    }
    filtered_new_scoring = [
        item for item in new_scoring
        if not (
            (item.get('field_key') and item.get('field_key') in human_keys)
            or (
                _norm_title(item.get('title'))
                and _norm_title(item.get('title')) in human_titles
            )
        )
    ]
    new_titles = {
        _norm_title(item.get('title')) for item in filtered_new_scoring
        if _norm_title(item.get('title'))
    }
    new_keys = {
        item.get('field_key') for item in filtered_new_scoring if item.get('field_key')
    }
    preserved: list[dict] = list(human_items)
    for old in existing_scoring:
        if old in human_items:
            continue
        key = old.get('field_key')
        title = _norm_title(old.get('title'))
        if (key and key in new_keys) or (title and title in new_titles):
            continue
        if _legacy_covered_by_payload(old, filtered_new_scoring):
            continue
        kept = dict(old)
        kept['review_status'] = 'conflict'
        kept['review_note'] = kept.get('review_note') or '本次抽取结果未覆盖该评分项，已保留原记录待人工核对'
        preserved.append(kept)
    return non_scoring_new + filtered_new_scoring + preserved


def _signature(item: dict) -> tuple:
    return (
        item.get('field_key'),
        item.get('title'),
        item.get('normalized_value'),
        item.get('raw_text'),
    )


def _state(item: dict) -> tuple:
    return (
        item.get('id'),
        item.get('category'),
        item.get('field_key'),
        item.get('title'),
        item.get('raw_text'),
        item.get('normalized_value'),
        item.get('review_status') or 'draft',
        item.get('review_note') or '',
        json.dumps(item.get('source_refs') or [], ensure_ascii=False, sort_keys=True),
    )


def _find_human_match(payload: dict, human_items: list[dict], assigned: set[str]) -> dict | None:
    for item in human_items:
        if item['id'] in assigned:
            continue
        if item.get('field_key') and item.get('field_key') == payload.get('field_key'):
            return item
    title = _norm_title(payload.get('title'))
    exact = [
        item for item in human_items
        if item['id'] not in assigned
        and item.get('review_status') != 'conflict'
        and _norm_title(item.get('title')) == title
    ]
    if len(exact) == 1:
        return exact[0]
    return None


def _payload_with_existing_identity(payload: dict, existing: dict) -> dict:
    """Keep the persisted id/timestamps when a canonical draft is refreshed."""
    updated = dict(payload)
    updated['id'] = existing['id']
    if existing.get('created_at'):
        updated['created_at'] = existing['created_at']
    if existing.get('updated_at'):
        updated['updated_at'] = existing['updated_at']
    return updated


def _same_rendering(candidate: dict, existing: dict) -> bool:
    keys = (
        'category', 'field_key', 'title', 'raw_text', 'normalized_value',
        'confidence', 'review_status', 'review_note', 'source_refs',
    )
    for key in keys:
        left = candidate.get(key)
        right = existing.get(key)
        if left is None and right is None:
            continue
        if left != right:
            return False
    return True


def resolve_scoring_items(
    existing: list[dict],
    payloads: list[dict],
    *,
    protected_ids: set[str] | None = None,
) -> tuple[list[dict], dict]:
    """Pure merge of persisted requirements + canonical scoring payloads.

    Shared by the write path (``sync_scoring_requirements``) and the read-only
    outline preview so both produce the same canonical view.

    Protection rules:
    - human-reviewed scoring items (confirmed/rejected/conflict) are kept as-is;
    - a draft scoring item referenced by a response row is never dropped: a
      legacy candidate is kept as conflict, and an obsolete canonical draft is
      kept as conflict rather than cascade-deleting its responses;
    - legacy extractor scoring candidates not covered by the parsed table are
      kept as conflict ("待人工核对") instead of being silently overwritten.
    """
    protected = set(protected_ids or ())
    non_scoring = [item for item in existing if item.get('category') != 'scoring']
    human_items = [
        item for item in existing
        if item.get('category') == 'scoring'
        and item.get('review_status') in {'confirmed', 'rejected', 'conflict'}
    ]
    draft_items = [
        item for item in existing
        if item.get('category') == 'scoring' and item.get('review_status') == 'draft'
    ]

    assigned_human: set[str] = set()
    unmatched_payloads: list[dict] = []
    for payload in payloads:
        human = _find_human_match(payload, human_items, assigned_human)
        if human:
            assigned_human.add(human['id'])
            continue
        unmatched_payloads.append(payload)

    canonical_by_key = {
        item.get('field_key'): item
        for item in draft_items
        if (item.get('field_key') or '').startswith('score:')
    }
    drafts_out: list[dict] = []
    selected_draft_ids: set[str] = set()
    for payload in unmatched_payloads:
        existing_draft = canonical_by_key.get(payload.get('field_key'))
        if existing_draft:
            selected_draft_ids.add(existing_draft['id'])
            candidate = _payload_with_existing_identity(payload, existing_draft)
            drafts_out.append(
                existing_draft if _same_rendering(candidate, existing_draft) else candidate
            )
        else:
            drafts_out.append(dict(payload))

    covered_payload_keys = {
        payload.get('field_key') for payload in payloads if payload.get('field_key')
    }
    preserved: list[dict] = []
    for draft in draft_items:
        if draft['id'] in selected_draft_ids:
            continue
        is_canonical = (draft.get('field_key') or '').startswith('score:')
        if is_canonical:
            covered = draft.get('field_key') in covered_payload_keys
            if covered:
                if draft['id'] in protected:
                    kept = dict(draft)
                    kept['review_status'] = 'conflict'
                    kept['review_note'] = (
                        kept.get('review_note')
                        or '该评分项已由人工审核项接替，原响应关联草稿保留待人工核对'
                    )
                    preserved.append(kept)
                continue
            # A structured draft missing from a later (possibly partial) parse
            # must stay traceable together with its original evidence.
            kept = dict(draft)
            kept['review_status'] = 'conflict'
            kept['review_note'] = (
                kept.get('review_note')
                or '最新解析结果未识别到该评分项，已保留原解析内容与证据待人工核对'
            )
            preserved.append(kept)
            continue
        if not _legacy_covered_by_payload(draft, payloads) or draft['id'] in protected:
            kept = dict(draft)
            kept['review_status'] = 'conflict'
            kept['review_note'] = (
                kept.get('review_note')
                or '旧评分候选未被最新评分表覆盖，已保留待人工核对'
            )
            preserved.append(kept)

    merged = non_scoring + human_items + drafts_out + preserved
    diagnostics = {
        'canonical_payloads': len(payloads),
        'matched_human': len(assigned_human),
        'unmatched_payloads': len(unmatched_payloads),
        'preserved_pending_review': len(preserved),
    }
    return merged, diagnostics


def _same_item_set(before: list[dict], after: list[dict]) -> bool:
    before_states = sorted((_state(item) for item in before), key=repr)
    after_states = sorted((_state(item) for item in after), key=repr)
    return before_states == after_states


def preview_scoring_items(
    *,
    document_version_id: str,
    user,
) -> list[dict]:
    """Read-only canonical scoring view for unsaved outline previews."""
    extractor = requirement_repo.latest_extractor_version(document_version_id, user)
    if not extractor:
        return []
    existing = requirement_repo.list_for_version(
        document_version_id, user, extractor_version=extractor,
    )
    if not existing:
        return existing
    blocks = load_parsed_blocks(document_version_id, user)
    entries = scoring_items_from_blocks(blocks) if blocks else []
    if not entries:
        return existing
    payloads = build_scoring_payloads(entries)
    protected = requirement_repo.linked_response_requirement_ids(document_version_id, user)
    merged, _ = resolve_scoring_items(existing, payloads, protected_ids=protected)
    return merged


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
    protected = requirement_repo.linked_response_requirement_ids(document_version_id, user)
    merged, _ = resolve_scoring_items(existing, payloads, protected_ids=protected)
    if _same_item_set(existing, merged):
        return None
    saved = requirement_repo.replace_drafts(
        project_id=project_id,
        document_version_id=document_version_id,
        job_id=job_id,
        items=merged,
        user=user,
        extractor_version=extractor,
    )
    return saved