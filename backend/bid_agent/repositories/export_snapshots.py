"""Read a consistent, transaction-bound source snapshot for approval and export."""
from __future__ import annotations

from bid_agent.core.identity import Principal
from bid_agent.repositories import bids as bids_repo
from bid_agent.repositories import requirements as requirement_repo
from bid_agent.repositories import responses as responses_repo
from bid_agent.repositories.platform import transaction


def collect_export_sources(
    *,
    bid_version_id: str | None,
    document_version_id: str | None,
    user: Principal,
) -> dict:
    """Read bid, requirements, and responses from one repeatable-read snapshot.

    SQLite opens a deferred read transaction whose first SELECT pins the WAL
    snapshot; PostgreSQL uses REPEATABLE READ so every statement below sees the
    same committed state. The returned dict is the sole source for both the
    approval content fingerprint and the rendered Word content.
    """
    with transaction(repeatable_read=True) as conn:
        bid = None
        if bid_version_id:
            bid = bids_repo.get_bid_version(bid_version_id, user, conn=conn)
        version_id = document_version_id or (bid or {}).get('document_version_id')
        response_rows: list[dict] = []
        if bid_version_id:
            response_rows = responses_repo.list_for_bid(bid_version_id, user, conn=conn)
        items: list[dict] = []
        extractor = None
        if version_id:
            extractor = requirement_repo.latest_extractor_version(
                version_id, user, conn=conn,
            )
            items = requirement_repo.list_for_version(
                version_id,
                user,
                extractor_version=extractor,
                conn=conn,
            )
    return {
        'bid': bid,
        'bid_version_id': bid_version_id,
        'document_version_id': version_id,
        'requirements': items,
        'extractor_version': extractor,
        'responses': response_rows,
    }