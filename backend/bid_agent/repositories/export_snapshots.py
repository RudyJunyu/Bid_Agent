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
    conn=None,
) -> dict:
    """Read bid, requirements, and responses from one repeatable-read snapshot.

    SQLite opens a deferred read transaction whose first SELECT pins the WAL
    snapshot; PostgreSQL uses REPEATABLE READ so every statement below sees the
    same committed state. The returned dict is the sole source for both the
    approval content fingerprint and the rendered Word content.

    When ``conn`` is supplied by a caller-owned write transaction (for example
    ``approve_run``), reads run on that connection so hashing and approval write
    share one atomic snapshot without nested transactions.
    """

    def _collect(active_conn) -> dict:
        bid = None
        if bid_version_id:
            bid = bids_repo.get_bid_version(bid_version_id, user, conn=active_conn)
        # A bid version is bound to a specific tender document version; prefer
        # that binding over caller-supplied document_version_id overrides so
        # approval hashing and export hashing always fingerprint the same scope.
        version_id = (bid or {}).get('document_version_id') or document_version_id
        response_rows: list[dict] = []
        if bid_version_id:
            response_rows = responses_repo.list_for_bid(
                bid_version_id, user, conn=active_conn, include_orphans=False,
            )
        items: list[dict] = []
        extractor = None
        if version_id:
            extractor = requirement_repo.latest_extractor_version(
                version_id, user, conn=active_conn,
            )
            items = requirement_repo.list_for_version(
                version_id,
                user,
                extractor_version=extractor,
                conn=active_conn,
            )
        return {
            'bid': bid,
            'bid_version_id': bid_version_id,
            'document_version_id': version_id,
            'requirements': items,
            'extractor_version': extractor,
            'responses': response_rows,
        }

    if conn is not None:
        return _collect(conn)
    with transaction(repeatable_read=True) as owned_conn:
        return _collect(owned_conn)
