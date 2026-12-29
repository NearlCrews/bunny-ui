"""Apply the retention floors and the storage decision while observations are ingested.

Admission and projection call these functions inside their own transactions. Whatever they
omit stays visible: a receipt keeps its identity and digest, and source coverage names the
reason. Nothing here measures storage or deletes history. Duplicate and telemetry detail is
only marked as temporary here, and `bunnyui.storage.retention` reduces it after settlement.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from bunnyui.domain.retention import StoragePressure
from bunnyui.domain.rollups import Grain, bucket_start
from bunnyui.storage.disk_usage import read_storage_status, record_storage_loss
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ingestion_identity
from bunnyui.storage.message_tables import MessageInputRow
from bunnyui.storage.retention import (
    LIMITED_KIND,
    TEMPORARY_DUPLICATES_NOTE,
    TEMPORARY_TELEMETRY_NOTE,
    stored_receipt_matches,
)
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.rollups import mark_dirty, mark_interval_dirty
from bunnyui.storage.rule_tables import RuleMessageInputRow
from bunnyui.storage.source_tables import SourceCoverageRow
from sqlalchemy import bindparam, delete, func, select, text
from sqlalchemy.dialects.postgresql import JSONB, insert
from sqlalchemy.orm import Session

# Drop reasons.
LATE_BEYOND_WINDOW = "late_beyond_window"
DETAIL_EXPIRED = "detail_expired"
STORAGE_LIMIT = "storage_limit"
IDENTITY_RECORD_BUDGET = "identity_record_budget"
# Retention states of a receipt. A receipt refused at the limit uses STORAGE_LIMIT.
RAW_OMITTED = "raw_omitted"
# The note on an observation whose raw bytes were not kept.
RAW_NOTE = "raw_payload_omitted"
RAW_COVERAGE_NOTE = "Raw packet bytes omitted: storage_limit"
LATE_COVERAGE_NOTE = f"Observation loss: {LATE_BEYOND_WINDOW}"

_INSTANT = timedelta(microseconds=1)
# No summary covers times outside these limits. A host whose clock was wrong can report
# them, and their bucket arithmetic could leave the calendar.
_FIRST_SUMMARY = datetime(2000, 1, 1, tzinfo=UTC)
_LAST_SUMMARY = datetime(9999, 12, 31, tzinfo=UTC)
_ROLLUPS = "bunnyui.rollups_available"
# The same text form that pruning uses, because both write the same digest column.
_DIGEST = "encode(sha256(convert_to(CAST({} AS text), 'UTF8')), 'hex')"


# Floors


def _floors(session: Session) -> tuple[datetime | None, datetime | None]:
    row = session.execute(
        select(MaintenanceStateRow.late_floor, MaintenanceStateRow.detail_floor)
    ).one_or_none()
    return (row[0], row[1]) if row is not None else (None, None)


def late_receipt_reason(session: Session, received_at: datetime) -> str | None:
    """Explain why a record is too old to enter history, or return None when it is not.

    A floor that maintenance has not set yet refuses nothing.
    """
    late, detail = _floors(session)
    if detail is not None and received_at < detail:
        return DETAIL_EXPIRED
    if late is not None and received_at < late:
        return LATE_BEYOND_WINDOW
    return None


def detail_admission_floor(session: Session) -> datetime | None:
    """Return the earliest receive time that history accepts, or None without a limit.

    Work for an earlier time is refused, so it needs no daily partition.
    """
    floors = [floor for floor in _floors(session) if floor is not None]
    return max(floors).astimezone(UTC) if floors else None


# Receipts


def discard_message_inputs(session: Session, receipt_id: str) -> None:
    """A receipt that never enters history has no use for either copy of its text."""
    session.execute(delete(MessageInputRow).where(MessageInputRow.receipt_id == receipt_id))
    session.execute(delete(RuleMessageInputRow).where(RuleMessageInputRow.receipt_id == receipt_id))


@dataclass(frozen=True)
class ReceiptContent:
    """What a new receipt stores of its observation."""

    payload: dict[str, Any] | None
    payload_digest: str | None = None
    retention_state: str | None = None


def storage_decision(session: Session) -> StoragePressure:
    """Return the stored decision. Storage that was never measured restricts nothing."""
    return read_storage_status(session).pressure


def admitted_content(
    session: Session, payload: dict[str, Any], pressure: StoragePressure
) -> ReceiptContent:
    """Choose what a new receipt keeps. The digest always covers the submitted payload."""
    if not pressure.retain_raw and _has_raw(payload):
        return ReceiptContent(
            _without_raw(payload), _submitted_digest(session, payload), RAW_OMITTED
        )
    return ReceiptContent(payload)


def receipt_matches(
    session: Session, receipt: IngestionReceiptRow, payload: dict[str, Any]
) -> bool:
    """Compare a retry with everything that its receipt still proves about the first attempt.

    A receipt with a digest no longer holds the submitted payload, even when it holds a
    payload without raw bytes. Every comparison uses PostgreSQL's form of each number.
    """
    if receipt.payload_digest is None:
        return stored_receipt_matches(session, receipt.id, payload)
    return receipt.payload_digest == _submitted_digest(session, payload)


def omit_raw(session: Session, receipt: IngestionReceiptRow) -> None:
    """Remove the raw bytes of a receipt that was admitted before the storage decision."""
    payload = receipt.admitted_payload
    if not _has_raw(payload):
        return
    _keep_digest(session, receipt)
    receipt.payload, receipt.retention_state = _without_raw(payload), RAW_OMITTED


def compact_receipt(session: Session, receipt: IngestionReceiptRow, state: str) -> None:
    """Keep only the identity and digest of a receipt that history will not hold."""
    release_payload(session, receipt)
    receipt.retention_state = state


def release_payload(session: Session, receipt: IngestionReceiptRow) -> None:
    """Remove a receipt's payload, and keep the digest that still recognizes a retry."""
    if receipt.payload is not None:
        _keep_digest(session, receipt)
        receipt.payload = None


def _has_raw(payload: dict[str, Any]) -> bool:
    return payload.get("ciphertext") is not None


def _without_raw(payload: dict[str, Any]) -> dict[str, Any]:
    return {**payload, "ciphertext": None, "notes": [*payload.get("notes", ()), RAW_NOTE]}


def _submitted_digest(session: Session, payload: dict[str, Any]) -> str:
    statement = text(f"SELECT {_DIGEST.format('CAST(:payload AS jsonb)')}").bindparams(
        bindparam("payload", type_=JSONB())
    )
    return str(session.scalar(statement, {"payload": payload}))


def _keep_digest(session: Session, receipt: IngestionReceiptRow) -> None:
    """Record the digest of the stored payload, unless an earlier one describes more."""
    if receipt.payload_digest is not None:
        return
    session.flush()
    statement = text(f"SELECT {_DIGEST.format('payload')} FROM ingestion_receipt WHERE id = :id")
    receipt.payload_digest = str(session.scalar(statement, {"id": receipt.id}))


# Summaries


def _rollups_available(session: Session) -> bool:
    """Look for the summary tables once per session.

    An earlier migration fills the evidence tables before the summary tables exist.
    """
    available = session.info.get(_ROLLUPS)
    if available is None:
        available = bool(session.scalar(select(func.to_regclass("rollup_bucket").is_not(None))))
        session.info[_ROLLUPS] = available
    return bool(available)


def mark_changed_times(
    session: Session, times: Iterable[datetime], *, record_final_changes: bool = True
) -> None:
    """Mark the summaries of every old and new time that a projection changed."""
    changed = (at.astimezone(UTC) for at in times)
    marked = {at for at in changed if _FIRST_SUMMARY <= at < _LAST_SUMMARY}
    if marked and _rollups_available(session):
        mark_dirty(session, marked, record_final_changes=record_final_changes)


def mark_changed_interval(
    session: Session, since: datetime, until: datetime, *, source_id: str | None = None
) -> None:
    """Mark the summaries that a changed coverage interval overlaps.

    Name the source before its coverage is added, or after it is withdrawn. Without a name,
    the added coverage must already be in the session. `mark_interval_dirty` explains why.
    An interval that ends before it starts is bad data. No summary could measure it.
    """
    since, until = since.astimezone(UTC), until.astimezone(UTC)
    if until < since:
        raise ValueError("a coverage interval cannot end before it starts")
    if until < _FIRST_SUMMARY or since >= _LAST_SUMMARY or not _rollups_available(session):
        return
    mark_interval_dirty(
        session, max(since, _FIRST_SUMMARY), min(until, _LAST_SUMMARY), source_id=source_id
    )


# Coverage


def record_omission(session: Session, receipt: IngestionReceiptRow, label: str, note: str) -> None:
    """Show, once per source and hour, that detail is limited although nothing was lost."""
    _extend_hour(session, receipt, label, kind=LIMITED_KIND, state="limited", note=note, count=0)


def record_temporary_detail(
    session: Session, receipt: IngestionReceiptRow, *, duplicate: bool, telemetry: bool
) -> None:
    """Mark the hour of a counted copy whose detail maintenance will reduce.

    Each kind has its own interval. Nothing is omitted yet, and the note says so.
    """
    if duplicate:
        record_omission(session, receipt, "temporary_duplicates", TEMPORARY_DUPLICATES_NOTE)
    if telemetry:
        record_omission(session, receipt, "temporary_telemetry", TEMPORARY_TELEMETRY_NOTE)


def record_drop_coverage(session: Session, receipt: IngestionReceiptRow) -> None:
    """Show a refused observation at its receive time, once per source and hour.

    The other drop reasons keep their existing counters. Detail before the detail floor
    can no longer be queried, so a loss there has no interval to describe.
    """
    reason = receipt.drop_reason
    if reason == STORAGE_LIMIT:
        since = receipt.received_at.astimezone(UTC)
        record_storage_loss(
            session, receipt.source_id, since, since + _INSTANT, 1, generation=receipt.generation
        )
    elif reason is not None and reason in {LATE_BEYOND_WINDOW, IDENTITY_RECORD_BUDGET}:
        _extend_hour(
            session,
            receipt,
            reason,
            kind="loss",
            state="gap",
            note=f"Observation loss: {reason}",
            count=1,
        )


def _extend_hour(
    session: Session,
    receipt: IngestionReceiptRow,
    label: str,
    *,
    kind: str,
    state: str,
    note: str,
    count: int,
) -> None:
    """Extend one hourly coverage row, from its first record to its last one."""
    since = receipt.received_at.astimezone(UTC)
    until = since + _INSTANT
    hour = bucket_start(Grain.HOURLY, since)
    # The extended row never leaves this hour, so the new record marks everything it changes.
    mark_changed_interval(session, since, until, source_id=receipt.source_id)
    statement = insert(SourceCoverageRow).values(
        id=ingestion_identity(
            "retention-coverage",
            label,
            receipt.source_id,
            str(receipt.generation),
            hour.isoformat(),
        ),
        source_id=receipt.source_id,
        kind=kind,
        since=since,
        until=until,
        state=state,
        note=note,
        dropped_count=count,
    )
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[SourceCoverageRow.id],
            set_={
                "since": func.least(SourceCoverageRow.since, statement.excluded.since),
                "until": func.greatest(SourceCoverageRow.until, statement.excluded.until),
                # New temporary detail opens an interval again that was already reduced.
                "note": statement.excluded.note,
                "dropped_count": SourceCoverageRow.dropped_count + statement.excluded.dropped_count,
            },
        )
    )
