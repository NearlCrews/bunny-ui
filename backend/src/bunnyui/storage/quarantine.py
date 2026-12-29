"""Set aside committed work that no retry can project, and keep the loss visible.

Only errors that the stored data itself causes qualify. A lost connection, a lock, a
serialization failure, or a missing partition can succeed later, so those errors stay
with the projector, which retries the work. A reason is always a fixed code. It never
contains a value from the payload or a database message.
"""

import re
from datetime import UTC, datetime, timedelta
from typing import cast

from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.storage.database import sqlstate
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    WorkQuarantineRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion_maintenance import discard_message_inputs, mark_changed_interval
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.partition_maintenance import partitionable
from bunnyui.storage.source_projection import EventData, project_ingestion_drop
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceCoverageRow
from sqlalchemy.exc import (
    DataError,
    DBAPIError,
    IntegrityError,
    ProgrammingError,
    SQLAlchemyError,
    StatementError,
)
from sqlalchemy.orm import Session

INVALID_PAYLOAD = "invalid_work_payload"
_REASON = re.compile(r"[a-z0-9_]{1,60}")
_DATA_ERRORS = (ValueError, KeyError, TypeError, OverflowError)
_INSTANT = timedelta(microseconds=1)
_LATEST_START = datetime.max.replace(tzinfo=UTC) - _INSTANT
# Payload values that select a row by its text ID. Another type can never match one, and
# the resulting database error would look like a temporary failure.
_IDENTIFIERS = {
    "mqtt.observation": ("receipt_id",),
    "mqtt.source.changed": ("source_id",),
    "mqtt.source.health": ("source_id",),
    "mqtt.source.gap": ("source_id", "gap_id"),
    "mqtt.source.check.finished": ("check_id",),
    "mqtt.node.enroll": ("source_id", "network_id"),
    "node.watch": ("node_id",),
    "node.position.override": ("node_id",),
}


class MalformedWork(ValueError):
    """Stored work that cannot become valid, described by one fixed code."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def check_identifiers(work: CommittedWork) -> None:
    if not isinstance(cast(object, work.payload), dict):
        raise MalformedWork(INVALID_PAYLOAD)
    for name in _IDENTIFIERS.get(work.kind, ()):
        if name in work.payload and not isinstance(work.payload[name], str):
            raise MalformedWork(INVALID_PAYLOAD)


def quarantine_reason(error: Exception) -> str | None:
    """Return a safe code for a permanent data error, or None for any other error."""
    if isinstance(error, MalformedWork):
        return error.reason
    if isinstance(error, SourceError):
        code = str(error.code)
        return code if _REASON.fullmatch(code) else INVALID_PAYLOAD
    if isinstance(error, SQLAlchemyError):
        return _database_reason(error)
    return INVALID_PAYLOAD if isinstance(error, _DATA_ERRORS) else None


def _database_reason(error: SQLAlchemyError) -> str | None:
    if isinstance(error, IntegrityError):
        # A row without a partition also reports a check violation, but it names no
        # constraint. Creating the partition fixes it, so the row is not bad data.
        diagnostics = getattr(error.orig, "diag", None)
        named = getattr(diagnostics, "constraint_name", None) is not None
        return None if sqlstate(error) == "23514" and not named else "integrity_violation"
    if isinstance(error, DataError):
        return "invalid_database_value"
    if isinstance(error, ProgrammingError):
        # The driver itself found no database form for a value. A server code here means
        # that the statement or schema is wrong, which is not the work's fault.
        return "invalid_database_value" if sqlstate(error) is None else None
    if isinstance(error, StatementError) and not isinstance(error, DBAPIError):
        return "invalid_database_value" if isinstance(error.orig, _DATA_ERRORS) else None
    return None


def quarantine_work(session: Session, work: CommittedWork, reason: str) -> tuple[str, EventData]:
    """Record one bad item, and return the event that makes the visible change known.

    An observation counts as recorded loss for its source. Another source report has no
    observation to count, so it only limits coverage. Work without a known source changes
    only the snapshot's count, so its event names no source, kind, or reason.
    """
    receipt = _receipt(session, work)
    if receipt is not None:
        source_id = receipt.source_id
        receipt.projected_at, receipt.drop_reason = utc_now(), reason
        discard_message_inputs(session, receipt.id)
        project_ingestion_drop(session, receipt.id, work.created_at)
    else:
        source_id = _configured_source(session, work)
    session.add(
        WorkQuarantineRow(
            work_id=work.id,
            kind=work.kind,
            source_id=source_id,
            reason=reason,
            quarantined_at=utc_now(),
        )
    )
    if source_id is not None:
        subject = "observation" if receipt is not None else "source report"
        since, until = _loss_interval(work, receipt)
        session.add(
            SourceCoverageRow(
                id=ingestion_identity("quarantine", str(work.id)),
                source_id=source_id,
                kind="loss",
                since=since,
                until=until,
                state="gap" if receipt is not None else "limited",
                note=f"Quarantined {subject}: {reason}",
                dropped_count=int(receipt is not None),
            )
        )
        mark_changed_interval(session, since, until)
    session.flush()
    if work.kind == "mqtt.observation":
        return work.kind, {"status": "dropped"}
    if source_id is not None:
        return "mqtt.source.health", {"source_id": source_id, "status": "quarantined"}
    return "projection.health", {"status": "quarantined", "count": 1}


def _loss_interval(
    work: CommittedWork, receipt: IngestionReceiptRow | None
) -> tuple[datetime, datetime]:
    """Place one loss in the shortest half-open interval that a coverage query can match.

    An interval with equal ends contains no time, so a query starting there would miss it.
    A receive time that history cannot store is replaced by the time the work was queued.
    """
    at = work.created_at
    if receipt is not None and partitionable(receipt.received_at.astimezone(UTC).date()):
        at = receipt.received_at
    since = min(at, _LATEST_START)
    return since, since + _INSTANT


def observation_receipt_id(work: CommittedWork) -> str | None:
    """Name the receipt that an observation item refers to, if its payload is readable."""
    return _identifier(work, "receipt_id") if work.kind == "mqtt.observation" else None


def _identifier(work: CommittedWork, name: str) -> str | None:
    if not isinstance(cast(object, work.payload), dict):
        return None
    value = work.payload.get(name)
    return value if isinstance(value, str) else None


def _receipt(session: Session, work: CommittedWork) -> IngestionReceiptRow | None:
    id = observation_receipt_id(work)
    receipt = session.get(IngestionReceiptRow, id) if id is not None else None
    return receipt if receipt is not None and receipt.projected_at is None else None


def _configured_source(session: Session, work: CommittedWork) -> str | None:
    id = _identifier(work, "source_id")
    known = id is not None and session.get(SourceConfigurationRow, id) is not None
    return id if known else None
