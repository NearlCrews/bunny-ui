"""Reject oversized live history slices before loading their JSON into the app."""

from datetime import datetime

from bunnyui.domain.workspace import WorkspaceQueryTooLarge
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from sqlalchemy import Text, cast, func, select
from sqlalchemy.orm import Session

MAX_HISTORY_QUERY_RECORDS = 20_000
MAX_HISTORY_QUERY_JSON_BYTES = 8 * 1024 * 1024


def require_history_budget(
    session: Session, since: datetime, until: datetime, record_limit: int
) -> None:
    """Measure the complete slice in PostgreSQL, without returning private payloads.

    These limits protect the current materialized query. SQL aggregates with bounded
    detail pages belong to retention work; a rejected slice never gets partial totals.
    The workspace caller uses one repeatable-read snapshot for this check and the read.
    """
    count, size = session.execute(
        select(
            func.count(),
            func.coalesce(
                func.sum(func.octet_length(cast(ObservationHistoryRow.payload, Text))), 0
            ),
        ).where(
            ObservationHistoryRow.received_at >= since,
            ObservationHistoryRow.received_at < until,
        )
    ).one()
    if count > min(record_limit, MAX_HISTORY_QUERY_RECORDS) or size > MAX_HISTORY_QUERY_JSON_BYTES:
        raise WorkspaceQueryTooLarge("workspace query exceeds ingestion record budget")
