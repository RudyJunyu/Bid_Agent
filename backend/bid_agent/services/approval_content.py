"""Deterministic content fingerprint bound to a review approval and checked on export."""
from __future__ import annotations

import hashlib
import json

from bid_agent.core.identity import Principal
from bid_agent.repositories import bids, requirements as requirement_repo, responses


def _json_safe(value):
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _requirement_fingerprint(items: list[dict]) -> list[dict]:
    keep = (
        'id', 'category', 'field_key', 'title', 'raw_text', 'normalized_value',
        'confidence', 'review_status', 'review_note', 'source_refs',
        'extractor_version',
    )
    return [
        _json_safe({key: item.get(key) for key in keep})
        for item in sorted(items or [], key=lambda item: str(item.get('id') or ''))
    ]


def _section_fingerprint(sections: list[dict]) -> list[dict]:
    keep = ('id', 'section_key', 'title', 'level', 'sort_order', 'body_markdown')
    return [
        _json_safe({key: section.get(key) for key in keep})
        for section in sorted(
            sections or [],
            key=lambda item: (
                int(item.get('sort_order') or 0),
                str(item.get('section_key') or ''),
                str(item.get('id') or ''),
            ),
        )
    ]


def _response_fingerprint(rows: list[dict]) -> list[dict]:
    keep = (
        'id', 'requirement_item_id', 'section_id', 'response_status', 'is_mandatory',
        'response_summary', 'missing_materials', 'notes', 'manual_fields',
        'deviation_status', 'deviation_description', 'deviation_confirmed_by',
        'deviation_confirmed_at', 'requirement_category', 'requirement_title',
        'requirement_raw_text', 'requirement_value', 'requirement_review_status',
        'requirement_field_key', 'section_key', 'section_title',
    )
    return [
        _json_safe({key: row.get(key) for key in keep})
        for row in sorted(rows or [], key=lambda item: str(item.get('id') or ''))
    ]


def compute_approval_content_hash(
    *,
    bid_version_id: str | None,
    document_version_id: str | None,
    user: Principal,
) -> str:
    """Hash every business content source that can affect review/approval/export.

    Covers: bid metadata/outline, section titles and bodies, latest extracted
    requirement items (including review status and scoring values/criteria as
    persisted fields), and response-matrix rows (including deviation state and
    internal notes). Timestamps/actors are intentionally excluded so an
    idempotent save with identical content does not invalidate approval.
    """
    payload: dict = {'schema': 1, 'bid_version_id': bid_version_id or None}
    version_id = document_version_id
    if bid_version_id:
        bid = bids.get_bid_version(bid_version_id, user)
        version_id = version_id or bid.get('document_version_id')
        payload.update({
            'bid_version_id': bid.get('id'),
            'title': bid.get('title') or '',
            'document_version_id': bid.get('document_version_id'),
            'outline_markdown': bid.get('outline_markdown') or '',
            'outline_tree': bid.get('outline_tree') or {},
            'sections': _section_fingerprint(bid.get('sections') or []),
            'responses': _response_fingerprint(responses.list_for_bid(bid_version_id, user)),
        })
    items: list[dict] = []
    if version_id:
        extractor = requirement_repo.latest_extractor_version(version_id, user)
        items = requirement_repo.list_for_version(
            version_id,
            user,
            extractor_version=extractor,
        )
    payload['document_version_id'] = version_id
    payload['requirements'] = _requirement_fingerprint(items)
    encoded = json.dumps(
        _json_safe(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(',', ':'),
    ).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()