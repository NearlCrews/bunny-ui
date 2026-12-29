"""Remove expired detail in small, provably safe steps.

Each function removes at most one batch, or advances one partition by one phase. When a
prerequisite is missing, it raises MaintenanceBlocked with a fixed reason and deletes
nothing. Fixture evidence, fixture work, and their idempotency keys never expire.

Three floors order everything. Records received before `late_floor` are refused by the
projector, so nothing before `settled_floor` can change. Detail before `detail_floor` is no
longer queryable. No floor ever moves backward.

A day's rows also support records outside that day. A later copy of the same packet reads
earlier copies back to `STORED_BASIS`, and the next day's summaries look back for the first
report of a metric. A day therefore retires only after both of those needs have ended.

Under storage pressure, the projector still stores every copy, and marks the hours whose
duplicate and telemetry detail is temporary. Two categories here reduce that detail once no
admissible record can change its packets and every summary that reads it is final. The
summaries therefore count complete detail, and need no separate counter. History rows stay
until their day is retired, because deleting them earlier would not return any space.
"""

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum
from typing import Any

from bunnyui.domain.observations import require_utc
from bunnyui.domain.packet_windows import REPLAY_WINDOW, STORED_BASIS
from bunnyui.domain.retention import DETAIL_RETENTION, ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import (
    LATE_ADMISSION,
    MAX_OCCURRENCE,
    SETTLE_GUARD,
    BlockedReason,
    MaintenanceBlocked,
)
from bunnyui.storage.database import sqlstate
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
)
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.partition_maintenance import LOCK_TIMEOUT_MILLISECONDS, partition_days
from bunnyui.storage.retention_tables import MaintenanceStateRow, PartitionRetirementRow
from bunnyui.storage.rollups import day_is_final, ensure_day_buckets
from bunnyui.storage.source_tables import RequestRow, SourceCoverageRow
from bunnyui.storage.sources import REQUEST_RETENTION
from sqlalchemy import (
    BigInteger,
    bindparam,
    column,
    delete,
    exists,
    func,
    literal,
    select,
    table,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

MAX_PRUNE_BATCH = 1000
# Longer than the 24-hour spool, so that every admissible retry still finds its receipt.
FINISHED_GRACE = ROLLUP_FINAL_DELAY
QUARANTINE_RETENTION = DETAIL_RETENTION
# How far before a new record a counted copy's packet can still change. A replay joins the
# packet that it repeats, which can have begun one 24-hour replay window earlier.
PACKET_REACH = REPLAY_WINDOW + MAX_OCCURRENCE
# Limited hours that one step examines. Most of them can have nothing to remove.
MAX_LIMITED_HOURS = 24
# The coverage of hours in which storage pressure limits detail. A temporary note means that
# the detail is still complete. The other note replaces it when the hour was reduced.
LIMITED_KIND = "retention"
TEMPORARY_DUPLICATES_NOTE = (
    "Duplicate receptions keep full detail only until their summaries are final: storage_limit"
)
REDUCED_DUPLICATES_NOTE = (
    "Duplicate receptions reduced to the first and last of each kind: storage_limit"
)
TEMPORARY_TELEMETRY_NOTE = (
    "Telemetry samples keep detail only until their summaries are final: storage_limit"
)
REDUCED_TELEMETRY_NOTE = "Telemetry samples kept only in summaries: storage_limit"
RETIREMENT_LOCK = 478033288746
DETACH_TIMEOUT_MILLISECONDS = 5000
# This application stored nothing before this time. A pending receipt from a host whose clock
# was wrong can carry an earlier one, which must not underflow the calendar.
_EARLIEST_FLOOR = datetime(2000, 1, 1, tzinfo=UTC)
# Lock timeout, deadlock, and statement timeout. The next step continues from the catalog.
_RETRYABLE = {
    "55P03": "lock_timeout",
    "40P01": "deadlock",
    "57014": "statement_timeout",
}

type Transaction = Callable[[], AbstractContextManager[Session]]
# Frees one expired request and its work keys, or returns False while its work is pending.
# The source repository owns that rule and supplies it.
type RequestRelease = Callable[[Session, RequestRow], bool]


# Floors


@dataclass(frozen=True)
class RetentionFloors:
    late: datetime | None
    settled: datetime | None
    detail: datetime | None


def _state(session: Session, *, lock: bool = False) -> MaintenanceStateRow:
    state = session.get(MaintenanceStateRow, 1, with_for_update=lock, populate_existing=True)
    if state is None:
        raise RuntimeError("maintenance state is missing")
    return state


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def read_floors(session: Session) -> RetentionFloors:
    state = _state(session)
    return RetentionFloors(
        _utc(state.late_floor), _utc(state.settled_floor), _utc(state.detail_floor)
    )


def activate_guarantees(
    session: Session, *, late_fence: bool = False, digest_retry: bool = False
) -> None:
    """Record a guarantee that the running projector or admission now provides.

    A caller sets `late_fence` once the projector refuses every record received before
    `late_floor`, and `digest_retry` once admission uses `stored_receipt_matches`. Pruning
    that depends on a guarantee stays blocked until then. A guarantee is never withdrawn,
    because pruning may already have relied on it.
    """
    state = _state(session, lock=True)
    state.late_fence_active = state.late_fence_active or late_fence
    state.digest_retry_active = state.digest_retry_active or digest_retry
    session.flush()


def advance_floors(session: Session, now: datetime) -> RetentionFloors:
    """Move the late and settled floors forward, but never past work that still waits.

    A backlog therefore delays settlement. Pending work of any kind counts, because a
    source report can still change the coverage of the time when it was queued.
    """
    require_utc(now)
    state = _state(session, lock=True)
    waiting = (
        session.scalar(
            select(func.min(IngestionReceiptRow.received_at)).where(
                IngestionReceiptRow.projected_at.is_(None)
            )
        ),
        session.scalar(
            select(func.min(CommittedWork.created_at)).where(CommittedWork.processed_at.is_(None))
        ),
    )
    late = min([now - LATE_ADMISSION, *(at for at in waiting if at is not None)])
    late = max(late, state.late_floor or _EARLIEST_FLOOR)
    settled = max(late - SETTLE_GUARD, state.settled_floor or _EARLIEST_FLOOR - SETTLE_GUARD)
    state.late_floor, state.settled_floor = late, settled
    session.flush()
    return RetentionFloors(_utc(late), _utc(settled), _utc(state.detail_floor))


def bump_detail_revision(session: Session) -> None:
    """Record that this transaction changes what a detail query can return.

    Maintenance publishes no event, so a reader that continues an earlier traversal finds
    the change only here. The caller's transaction commits or discards both together.
    """
    session.execute(
        update(MaintenanceStateRow)
        .values(detail_revision=MaintenanceStateRow.detail_revision + 1)
        .execution_options(synchronize_session=False)
    )


def _fenced_floor(session: Session) -> datetime:
    """Return the settled floor, once late records can no longer pass below it."""
    state = _state(session)
    if not state.late_fence_active:
        raise MaintenanceBlocked(BlockedReason.LATE_FENCE_INACTIVE)
    if state.settled_floor is None:
        raise MaintenanceBlocked(BlockedReason.NOT_SETTLED)
    return state.settled_floor


# Receipt digests

# PostgreSQL's own text form of a stored payload. Its key order and number form do not
# depend on the client that submitted it.
_DIGEST = "encode(sha256(convert_to(CAST({} AS text), 'UTF8')), 'hex')"


def stored_receipt_matches(session: Session, receipt_id: str, payload: dict[str, Any]) -> bool:
    """Compare a retry with its receipt, whether or not the receipt's payload was removed.

    Both comparisons happen in PostgreSQL, where a number has one stored form.
    """
    submitted = "CAST(:payload AS jsonb)"
    statement = text(
        f"SELECT CASE WHEN payload_digest IS NOT NULL "
        f"THEN payload_digest = {_DIGEST.format(submitted)} "
        f"ELSE payload = {submitted} END "
        "FROM ingestion_receipt WHERE id = :id"
    ).bindparams(bindparam("payload", type_=JSONB()))
    return bool(session.scalar(statement, {"id": receipt_id, "payload": payload}))


# Pruning


class PruneCategory(StrEnum):
    """What one batch removes. The order lets each category satisfy the next one."""

    CACHE_REFERENCES = "cache_references"
    RECEIPT_PAYLOADS = "receipt_payloads"
    DUPLICATE_RECEPTIONS = "duplicate_receptions"
    TELEMETRY_SAMPLES = "telemetry_samples"
    QUARANTINE = "quarantine"
    FINISHED_WORK = "finished_work"
    RECEIPTS = "receipts"
    PACKET_KEYS = "packet_keys"
    POSITIONS = "positions"
    COVERAGE = "coverage"
    SOURCE_GENERATIONS = "source_generations"
    SOURCE_REQUESTS = "source_requests"
    STORAGE_TRANSITIONS = "storage_transitions"
    STORAGE_SAMPLES = "storage_samples"


@dataclass(frozen=True)
class PruneResult:
    category: PruneCategory
    removed: int
    # A full batch can have more rows behind it.
    more: bool


# A radio's newest settled change stays, because it still suppresses the next repeat and
# precedes every later one. Everything before it is unreachable from admissible records. A
# repeat after it can go only while both carry the same value.
_CACHE_REFERENCES = """
WITH expired AS (
    SELECT r.cache_key, r.received_at, r.order_id FROM cached_receipt AS r
    WHERE r.received_at < :settled AND (
        EXISTS (SELECT 1 FROM cached_receipt AS a
            WHERE a.cache_key = r.cache_key AND a.in_history AND a.received_at < :settled
                AND (a.received_at, a.order_id) > (r.received_at, r.order_id))
        OR (NOT r.in_history AND r.value_digest = (
            SELECT a.value_digest FROM cached_receipt AS a
            WHERE a.cache_key = r.cache_key AND a.in_history
                AND (a.received_at, a.order_id) < (r.received_at, r.order_id)
            ORDER BY a.received_at DESC, a.order_id DESC LIMIT 1)))
    ORDER BY r.cache_key, r.received_at, r.order_id LIMIT :limit
), removed AS (
    DELETE FROM cached_receipt AS c USING expired AS e
    WHERE c.cache_key = e.cache_key AND c.received_at = e.received_at
        AND c.order_id = e.order_id
    RETURNING c.receipt_id, c.in_history
), released AS (
    UPDATE ingestion_receipt AS i SET retention_state = 'repeat_compacted'
    FROM removed AS d WHERE i.id = d.receipt_id AND NOT d.in_history
)
SELECT count(*) FROM removed
"""

# History holds the same observation, except for a dropped record and a compacted repeat.
_RECEIPT_PAYLOADS = f"""
WITH finished AS (
    SELECT r.id FROM ingestion_receipt AS r
    WHERE r.payload IS NOT NULL AND r.received_at < :settled AND r.projected_at < :finished
        AND NOT EXISTS (SELECT 1 FROM cached_receipt AS c
            WHERE c.receipt_id = r.id AND NOT c.in_history)
        AND NOT EXISTS (SELECT 1 FROM work_quarantine AS q
            WHERE CAST(q.work_id AS text) = r.id)
        AND (r.drop_reason IS NOT NULL OR r.retention_state = 'repeat_compacted'
            OR EXISTS (SELECT 1 FROM observation_history AS h
                WHERE h.received_at = r.received_at AND h.receipt_id = r.id))
    ORDER BY r.received_at, r.id LIMIT :limit
), compacted AS (
    UPDATE ingestion_receipt AS i
    SET payload_digest = coalesce(i.payload_digest, {_DIGEST.format("i.payload")}), payload = NULL
    FROM finished AS f WHERE i.id = f.id RETURNING i.id
)
SELECT count(*) FROM compacted
"""

# Copies retain every selector, including the receiver of relayed traffic. Each
# receiver stays distinct for node filters and signal evidence. The first and last of
# each kind stay in every hour, so a packet keeps its sources, its evidence, and the times
# at which each source first and last heard it.
_DUPLICATE_RECEPTIONS = """
WITH copies AS (
    SELECT id, received_at, count(*) OVER alike AS size,
        row_number() OVER (alike ORDER BY received_at, id) AS place
    FROM reception_fact
    WHERE source_id = :source AND counts_as_traffic AND NOT fixture
        AND received_at >= date_trunc('hour', CAST(:since AS timestamptz), 'UTC')
        AND received_at
            < date_trunc('hour', CAST(:since AS timestamptz), 'UTC') + interval '1 hour'
    WINDOW alike AS (PARTITION BY packet, connection, ingest_class, decode_state, authenticity,
        via_mqtt, evidence, updates_sender_last_heard, receiver)
), surplus AS (
    SELECT id FROM copies
    WHERE place > 1 AND place < size AND received_at >= CAST(:since AS timestamptz)
        AND received_at < CAST(:until AS timestamptz)
    ORDER BY received_at, id LIMIT :limit
), removed AS (
    DELETE FROM reception_fact AS r USING surplus AS s WHERE r.id = s.id RETURNING r.id
)
SELECT count(*) FROM removed
"""

# The receipt names the source, because the sample's reception fact can be gone already.
# Current node metrics and the metadata baseline never read these samples.
_TELEMETRY_SAMPLES = """
WITH samples AS (
    SELECT t.id FROM telemetry_fact AS t
    JOIN ingestion_receipt AS r ON r.id = t.receipt_id
    WHERE r.source_id = :source AND t.counts_as_traffic AND NOT t.fixture
        AND t.received_at >= CAST(:since AS timestamptz)
        AND t.received_at < CAST(:until AS timestamptz)
    ORDER BY t.received_at, t.id LIMIT :limit
), removed AS (
    DELETE FROM telemetry_fact AS t USING samples AS s WHERE t.id = s.id RETURNING t.id
)
SELECT count(*) FROM removed
"""

# Quarantined work, its receipt, and the record of the failure expire together. A fixture's
# work key must survive, so its quarantine record does too.
_QUARANTINE = """
WITH expired AS (
    SELECT q.work_id, q.kind FROM work_quarantine AS q
    WHERE q.quarantined_at < :before AND q.kind <> 'fixture.load'
        AND NOT EXISTS (SELECT 1 FROM committed_work AS w
            WHERE w.id = q.work_id AND w.processed_at IS NULL)
        AND NOT EXISTS (SELECT 1 FROM observation_history AS h
            JOIN ingestion_receipt AS i ON h.received_at = i.received_at AND h.receipt_id = i.id
            WHERE i.id = CAST(q.work_id AS text))
        AND NOT EXISTS (SELECT 1 FROM cached_receipt AS c
            WHERE c.receipt_id = CAST(q.work_id AS text) AND NOT c.in_history)
    ORDER BY q.quarantined_at, q.work_id LIMIT :limit
), receipts AS (
    DELETE FROM ingestion_receipt AS i USING expired AS e
    WHERE e.kind = 'mqtt.observation' AND i.id = CAST(e.work_id AS text)
), work AS (
    DELETE FROM committed_work AS w USING expired AS e WHERE w.id = e.work_id
), removed AS (
    DELETE FROM work_quarantine AS q USING expired AS e WHERE q.work_id = e.work_id
    RETURNING q.work_id
)
SELECT count(*) FROM removed
"""

# Observation receipts and random health keys permit early cleanup. Other supported
# mutation work expires after 90 days and after its request slot is released. Fixture
# keys and unknown future work kinds always survive.
_FINISHED_WORK = """
WITH finished AS (
    SELECT w.id FROM committed_work AS w
    WHERE w.processed_at < :finished
        AND (w.kind IN ('mqtt.source.health', 'rules.changed', 'messages.changed')
            OR (w.kind = 'mqtt.observation'
            AND EXISTS (SELECT 1 FROM ingestion_receipt AS r
                WHERE r.id = CAST(w.id AS text) AND r.projected_at IS NOT NULL))
            OR (w.processed_at < :before AND w.kind IN (
                'mqtt.source.gap', 'mqtt.source.changed', 'mqtt.node.enroll',
                'mqtt.source.check.finished', 'node.position.override', 'node.watch',
                'storage.health', 'storage.policy.changed')
                AND NOT EXISTS (SELECT 1 FROM source_request AS r
                    WHERE w.idempotency_key = r.id || chr(58) || 'projection'
                    OR starts_with(w.idempotency_key, r.id || ':source:'))))
        AND NOT EXISTS (SELECT 1 FROM work_quarantine AS q WHERE q.work_id = w.id)
    ORDER BY w.processed_at, w.id LIMIT :limit
), removed AS (
    DELETE FROM committed_work AS w USING finished AS f WHERE w.id = f.id RETURNING w.id
)
SELECT count(*) FROM removed
"""

_STORAGE_TRANSITIONS = """
WITH expired AS (
    SELECT t.id FROM storage_transition AS t
    WHERE t.occurred_at < :before AND t.queued_at IS NOT NULL
        AND NOT EXISTS (SELECT 1 FROM committed_work AS w
            WHERE w.idempotency_key = 'storage.health:' || CAST(t.id AS text))
    ORDER BY t.occurred_at, t.id LIMIT :limit
), removed AS (
    DELETE FROM storage_transition AS t USING expired AS e WHERE t.id = e.id RETURNING t.id
)
SELECT count(*) FROM removed
"""
_STORAGE_SAMPLES = """
WITH expired AS (
    SELECT day FROM storage_sample WHERE measured_at < :before ORDER BY day LIMIT :limit
), removed AS (
    DELETE FROM storage_sample AS s USING expired AS e WHERE s.day = e.day RETURNING s.day
)
SELECT count(*) FROM removed
"""


# A receipt follows its history and its work. Admission would otherwise reuse the work ID.
_RECEIPTS = """
WITH expired AS (
    SELECT r.id FROM ingestion_receipt AS r
    WHERE r.received_at < :detail AND r.projected_at < :finished
        AND NOT EXISTS (SELECT 1 FROM committed_work AS w
            WHERE w.idempotency_key = 'mqtt.observation:' || r.id)
        AND NOT EXISTS (SELECT 1 FROM cached_receipt AS c
            WHERE c.receipt_id = r.id AND NOT c.in_history)
        AND NOT EXISTS (SELECT 1 FROM work_quarantine AS q
            WHERE CAST(q.work_id AS text) = r.id)
        AND NOT EXISTS (SELECT 1 FROM observation_history AS h
            WHERE h.received_at = r.received_at AND h.receipt_id = r.id)
    ORDER BY r.received_at, r.id LIMIT :limit
), removed AS (
    DELETE FROM ingestion_receipt AS i USING expired AS e WHERE i.id = e.id RETURNING i.id
)
SELECT count(*) FROM removed
"""

# expires_at is already 24 hours after the end of the occurrence window.
_PACKET_KEYS = """
WITH expired AS (
    SELECT id FROM packet_key WHERE expires_at < :settled ORDER BY expires_at, id LIMIT :limit
), removed AS (
    DELETE FROM packet_key AS k USING expired AS e WHERE k.id = e.id RETURNING k.id
)
SELECT count(*) FROM removed
"""

# Selection at any queryable time starts from the newest earlier candidate of each series,
# and from the fix that it names. A fix stays until no other candidate names it.
_POSITIONS = """
WITH expired AS (
    SELECT p.id FROM position_candidate AS p
    WHERE p.received_at < :detail
        AND EXISTS (SELECT 1 FROM position_candidate AS n
            WHERE n.node_id = p.node_id AND n.fallback = p.fallback AND n.received_at < :detail
                AND (n.received_at, n.id) > (p.received_at, p.id))
        AND NOT EXISTS (SELECT 1 FROM position_candidate AS n
            WHERE n.effective_id = p.id AND n.id <> p.id)
    ORDER BY p.received_at, p.id LIMIT :limit
), removed AS (
    DELETE FROM position_candidate AS p USING expired AS e WHERE p.id = e.id RETURNING p.id
)
SELECT count(*) FROM removed
"""

# The projector continues each source's timeline from its newest row, however old it is.
_COVERAGE = """
WITH expired AS (
    SELECT c.id FROM source_coverage AS c
    WHERE c.until < :detail AND (c.kind <> 'timeline'
        OR EXISTS (SELECT 1 FROM source_coverage AS n
            WHERE n.source_id = c.source_id AND n.kind = 'timeline'
                AND (n.until, n.since, n.id) > (c.until, c.since, c.id)))
    ORDER BY c.until, c.id LIMIT :limit
), removed AS (
    DELETE FROM source_coverage AS c USING expired AS e WHERE c.id = e.id RETURNING c.id
)
SELECT count(*) FROM removed
"""

# A spooled record can name an old generation as its origin, so one that a pending receipt
# names also stays.
_SOURCE_GENERATIONS = """
WITH expired AS (
    SELECT g.source_id, g.generation FROM source_generation AS g
    JOIN source_configuration AS s ON s.id = g.source_id
    WHERE g.generation < s.generation
        AND EXISTS (SELECT 1 FROM source_generation AS n
            WHERE n.source_id = g.source_id AND n.generation > g.generation
                AND n.started_at < :detail)
        AND NOT EXISTS (SELECT 1 FROM ingestion_receipt AS r
            WHERE r.projected_at IS NULL AND r.source_id = g.source_id
                AND g.generation IN (r.generation, r.origin_generation))
    ORDER BY g.source_id, g.generation LIMIT :limit
), removed AS (
    DELETE FROM source_generation AS g USING expired AS e
    WHERE g.source_id = e.source_id AND g.generation = e.generation RETURNING g.generation
)
SELECT count(*) FROM removed
"""


def prune(
    session: Session,
    category: PruneCategory,
    now: datetime,
    release_request: RequestRelease,
    *,
    limit: int = MAX_PRUNE_BATCH,
) -> PruneResult:
    """Remove one batch, or raise MaintenanceBlocked when that is not proven safe."""
    require_utc(now)
    if not 1 <= limit <= MAX_PRUNE_BATCH:
        raise ValueError("a prune batch must contain between 1 and 1000 rows")
    match category:
        case PruneCategory.SOURCE_REQUESTS:
            removed = _release_requests(session, now, release_request, limit)
        case PruneCategory.DUPLICATE_RECEPTIONS:
            removed = _reduce_detail(
                session,
                _DUPLICATE_RECEPTIONS,
                TEMPORARY_DUPLICATES_NOTE,
                REDUCED_DUPLICATES_NOTE,
                limit,
            )
        case PruneCategory.TELEMETRY_SAMPLES:
            removed = _reduce_detail(
                session,
                _TELEMETRY_SAMPLES,
                TEMPORARY_TELEMETRY_NOTE,
                REDUCED_TELEMETRY_NOTE,
                limit,
            )
        case _:
            removed = _prune_rows(session, category, now, limit)
    return PruneResult(category, removed, removed == limit)


def _reduce_detail(
    session: Session, statement: str, temporary: str, reduced: str, limit: int
) -> int:
    """Remove one batch from the oldest marked hour, once nothing can need that detail.

    The coverage row of each hour is both the bound of the search and the progress marker,
    so an interrupted step continues where it stopped. An hour that is not ready also delays
    the later ones, which cannot be ready before it.
    """
    _fenced_floor(session)
    late = _state(session).late_floor
    if late is None:
        raise MaintenanceBlocked(BlockedReason.NOT_SETTLED)
    hours = session.scalars(
        select(SourceCoverageRow)
        .where(
            SourceCoverageRow.kind == LIMITED_KIND,
            SourceCoverageRow.note == temporary,
            SourceCoverageRow.until <= late - PACKET_REACH,
        )
        .order_by(SourceCoverageRow.since, SourceCoverageRow.id)
        .limit(MAX_LIMITED_HOURS)
    ).all()
    final: set[date] = set()
    removed, changed = 0, False
    for hour in hours:
        # The next bucket looks back by one occurrence to find a metric's first report.
        days = {at.astimezone(UTC).date() for at in (hour.since, hour.until + MAX_OCCURRENCE)}
        if not all(day_is_final(session, day) for day in days - final):
            break
        final |= days
        values = {"source": hour.source_id, "since": hour.since, "until": hour.until}
        removed = int(session.execute(text(statement), {**values, "limit": limit}).scalar_one())
        # A full batch removed facts, and any smaller one completes the hour's note.
        changed = True
        if removed < limit:
            hour.note = reduced
        if removed:
            break
    session.flush()
    if changed:
        bump_detail_revision(session)
    return removed


def _prune_rows(session: Session, category: PruneCategory, now: datetime, limit: int) -> int:
    finished = now - FINISHED_GRACE
    values: dict[str, Any]
    match category:
        case PruneCategory.CACHE_REFERENCES:
            statement, values = _CACHE_REFERENCES, {"settled": _fenced_floor(session)}
        case PruneCategory.RECEIPT_PAYLOADS:
            settled = _fenced_floor(session)
            if not _state(session).digest_retry_active:
                raise MaintenanceBlocked(BlockedReason.DIGEST_RETRY_INACTIVE)
            statement, values = _RECEIPT_PAYLOADS, {"settled": settled, "finished": finished}
        case PruneCategory.QUARANTINE:
            statement, values = _QUARANTINE, {"before": now - QUARANTINE_RETENTION}
        case PruneCategory.FINISHED_WORK:
            statement, values = (
                _FINISHED_WORK,
                {"finished": finished, "before": now - DETAIL_RETENTION},
            )
        case PruneCategory.STORAGE_TRANSITIONS:
            statement, values = _STORAGE_TRANSITIONS, {"before": now - DETAIL_RETENTION}
        case PruneCategory.STORAGE_SAMPLES:
            statement, values = _STORAGE_SAMPLES, {"before": now - DETAIL_RETENTION}
        case PruneCategory.PACKET_KEYS:
            statement, values = _PACKET_KEYS, {"settled": _fenced_floor(session)}
        case _:
            # The detail floor moves only after its own checks, including the late fence.
            detail = _state(session).detail_floor
            if detail is None:
                return 0
            statement = {
                PruneCategory.RECEIPTS: _RECEIPTS,
                PruneCategory.POSITIONS: _POSITIONS,
                PruneCategory.COVERAGE: _COVERAGE,
                PruneCategory.SOURCE_GENERATIONS: _SOURCE_GENERATIONS,
            }[category]
            values = {"detail": detail}
            if category is PruneCategory.RECEIPTS:
                values["finished"] = finished
    session.flush()
    return int(session.execute(text(statement), {**values, "limit": limit}).scalar_one())


def _release_requests(session: Session, now: datetime, release: RequestRelease, limit: int) -> int:
    """Free expired requests whose work has finished. A pending one keeps its result."""
    expired = session.scalars(
        select(RequestRow.id)
        .where(RequestRow.created_at <= now - REQUEST_RETENTION)
        .order_by(RequestRow.created_at, RequestRow.id)
        .limit(limit)
    ).all()
    released = 0
    for key in expired:
        # A retry holds this same transaction lock while it reads or replaces its request.
        lock = int.from_bytes(hashlib.sha256(key.encode()).digest()[:8], "big", signed=True)
        if not session.scalar(select(func.pg_try_advisory_xact_lock(literal(lock, BigInteger())))):
            continue
        request = session.get(RequestRow, key, populate_existing=True)
        if request is None or request.created_at > now - REQUEST_RETENTION:
            continue
        released += release(session, request)
    session.flush()
    return released


# Partition retirement


class RetirementPhase(StrEnum):
    DETACHING = "detaching"
    DETACHED = "detached"
    DROPPED = "dropped"


@dataclass(frozen=True)
class RetirementStep:
    """What one call did to one day. A retry code means that nothing was lost by waiting."""

    day: date
    phase: RetirementPhase
    removed: int = 0
    retry: str | None = None


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _day_end(day: date) -> datetime:
    return _day_start(day) + timedelta(days=1)


def partition_name(day: date) -> str:
    return f"observation_history_{day:%Y%m%d}"


def next_expired_day(session: Session, now: datetime) -> date | None:
    """Return the oldest stored day whose last instant is at least 90 days old."""
    expired = [day for day in partition_days(session) if _day_end(day) <= now - DETAIL_RETENTION]
    return min(expired, default=None)


def next_fold_limit(session: Session, now: datetime) -> datetime | None:
    """Return the time that the metadata baseline must reach before the next retirement."""
    day = next_expired_day(session, now)
    return _day_end(day) if day is not None else None


def retire_next(
    transaction: Transaction,
    engine: Engine,
    now: datetime,
    *,
    limit: int = MAX_PRUNE_BATCH,
) -> RetirementStep | None:
    """Advance the oldest expired day by one phase, or return None when no day expired.

    The caller must have no open transaction. A concurrent detach waits for every earlier
    transaction that can see the partition, and it would otherwise wait for its caller.
    """
    require_utc(now)
    if not 1 <= limit <= MAX_PRUNE_BATCH:
        raise ValueError("a retirement batch must contain between 1 and 1000 rows")
    with transaction() as session:
        day = _unfinished_day(session)
        started = day is not None
        if day is None:
            day = next_expired_day(session, now)
            if day is None:
                return None
            # Ordinary seeding can miss a day without a partition, and the check below would
            # then wait forever. This commits first, so that a refusal does not undo it.
            ensure_day_buckets(session, (_day_end(day).date(),))
        attached = _attachment(session.connection(), day) is not None
    if not started:
        with transaction() as session:
            _require_retirable(session, day)
            _begin(session, day, now)
        return RetirementStep(day, RetirementPhase.DETACHING)
    if attached:
        error = _detach(engine, day)
        with transaction() as session:
            return _record_detach(session, day, now, error)
    with transaction() as session:
        return _clean_and_drop(session, day, now, limit)


def _unfinished_day(session: Session) -> date | None:
    return session.scalar(
        select(PartitionRetirementRow.day)
        .where(PartitionRetirementRow.phase != RetirementPhase.DROPPED.value)
        .order_by(PartitionRetirementRow.day)
        .limit(1)
    )


def _require_retirable(session: Session, day: date) -> None:
    """Prove that nothing still needs this day's rows. Each check has its own reason.

    Floors never move backward and a final bucket never opens again, so the proof also holds
    for every later phase of the retirement.
    """
    start, end = _day_start(day), _day_end(day)
    if _fenced_floor(session) < end:
        raise MaintenanceBlocked(BlockedReason.NOT_SETTLED)
    in_day = (IngestionReceiptRow.received_at >= start, IngestionReceiptRow.received_at < end)
    if _found(session, exists().where(*in_day, IngestionReceiptRow.projected_at.is_(None))):
        raise MaintenanceBlocked(BlockedReason.PENDING_RECEIPTS)
    state = _state(session)
    # The oldest admissible record reads same-packet copies this far back. The floor also
    # waits for pending receipts of later days, which the check above does not see.
    if state.late_floor is None or state.late_floor < end + STORED_BASIS:
        raise MaintenanceBlocked(BlockedReason.LATER_PACKETS_ADMISSIBLE)
    if not day_is_final(session, day):
        raise MaintenanceBlocked(BlockedReason.ROLLUPS_NOT_FINAL)
    if not day_is_final(session, end.date()):
        raise MaintenanceBlocked(BlockedReason.NEXT_DAY_NOT_FINAL)
    baseline = state.baseline_at
    if baseline is None or baseline < end:
        raise MaintenanceBlocked(BlockedReason.METADATA_NOT_FOLDED)
    # A repeat outside history can still need its receipt, and history needs its partition.
    if _found(
        session,
        exists().where(CachedReceiptRow.received_at < end, CachedReceiptRow.in_history.is_(False)),
    ):
        raise MaintenanceBlocked(BlockedReason.CACHE_REFERENCES_UNSETTLED)


def _found(session: Session, condition: Any) -> bool:
    return bool(session.scalar(select(condition)))


def _begin(session: Session, day: date, now: datetime) -> None:
    """Withdraw the day from queries before anything is removed from it."""
    state = _state(session, lock=True)
    end = _day_end(day)
    advances = state.detail_floor is None or state.detail_floor < end
    if advances:
        state.detail_floor = end
    row = session.get(PartitionRetirementRow, day)
    if row is None:
        row = PartitionRetirementRow(day=day, started_at=now)
        session.add(row)
    row.phase, row.attempts = RetirementPhase.DETACHING.value, 0
    row.last_error, row.updated_at = None, now
    session.flush()
    if advances:
        # Later phases remove only rows from before the floor, which no query returns.
        bump_detail_revision(session)


def _attachment(connection: Connection, day: date) -> str | None:
    """Read from the catalog whether the day is attached or part way through a detach."""
    pending = connection.execute(
        text(
            "SELECT inhdetachpending FROM pg_inherits "
            "WHERE inhrelid = to_regclass(CAST(:name AS text)) "
            "AND inhparent = to_regclass('observation_history')"
        ),
        {"name": partition_name(day)},
    ).scalar_one_or_none()
    if pending is None:
        return None
    return "pending" if pending else "attached"


def _detach(engine: Engine, day: date) -> str | None:
    """Detach one partition without blocking a reader, and return a code when it must wait.

    PostgreSQL refuses a concurrent detach inside a transaction, so this step needs its own
    autocommit connection. An advisory lock keeps two maintainers from detaching at once.
    A canceled detach leaves the partition pending, and only FINALIZE can complete it.
    """
    with engine.connect() as connection:
        connection = connection.execution_options(isolation_level="AUTOCOMMIT")
        # The session keeps its own limits and lock, so it never returns to the pool.
        connection.detach()
        locked = connection.execute(
            text("SELECT pg_try_advisory_lock(:lock)"), {"lock": RETIREMENT_LOCK}
        ).scalar_one()
        if not locked:
            return "retirement_busy"
        attachment = _attachment(connection, day)
        if attachment is None:
            return None
        connection.exec_driver_sql(f"SET lock_timeout = {LOCK_TIMEOUT_MILLISECONDS}")
        connection.exec_driver_sql(f"SET statement_timeout = {DETACH_TIMEOUT_MILLISECONDS}")
        mode = "FINALIZE" if attachment == "pending" else "CONCURRENTLY"
        try:
            connection.exec_driver_sql(
                f"ALTER TABLE observation_history DETACH PARTITION {partition_name(day)} {mode}"
            )
        except DBAPIError as error:
            code = _RETRYABLE.get(sqlstate(error) or "")
            if error.connection_invalidated or code is None:
                raise
            return code
    return None


def _record_detach(session: Session, day: date, now: datetime, error: str | None) -> RetirementStep:
    row = session.get(PartitionRetirementRow, day, with_for_update=True, populate_existing=True)
    if row is None:
        raise RuntimeError("partition retirement was not started")
    row.attempts += 1
    row.last_error, row.updated_at = error, now
    if error is None:
        row.phase = RetirementPhase.DETACHED.value
    session.flush()
    return RetirementStep(day, RetirementPhase(row.phase), retry=error)


def _clean_and_drop(session: Session, day: date, now: datetime, limit: int) -> RetirementStep:
    """Remove what only this day's rows named, and drop its table when nothing is left.

    The detached table is the list of affected packets. Its rows already left history, so
    no projection can recreate a packet that this step removes.
    """
    row = session.get(PartitionRetirementRow, day, with_for_update=True, populate_existing=True)
    if row is None:
        raise RuntimeError("partition retirement was not started")
    row.updated_at = now
    name = partition_name(day)
    present = session.scalar(select(func.to_regclass(name).is_not(None)))
    if present:
        removed = _prune_facts(session, _day_end(day), limit) or _prune_packets(
            session, name, limit
        )
        if removed:
            row.phase = RetirementPhase.DETACHED.value
            session.flush()
            return RetirementStep(day, RetirementPhase.DETACHED, removed)
        session.execute(
            text("SELECT set_config('lock_timeout', :limit, true)"),
            {"limit": f"{LOCK_TIMEOUT_MILLISECONDS}ms"},
        )
        session.connection().exec_driver_sql(f"DROP TABLE {name}")
    row.phase, row.last_error = RetirementPhase.DROPPED.value, None
    session.flush()
    return RetirementStep(day, RetirementPhase.DROPPED)


def _prune_facts(session: Session, before: datetime, limit: int) -> int:
    """Remove one batch of the oldest evidence rows that describe expired history."""
    for fact, at in (
        (ReceptionFact, ReceptionFact.received_at),
        (LinkFact, LinkFact.observed_at),
        (TelemetryFact, TelemetryFact.received_at),
    ):
        expired = (
            select(fact.id)
            .where(at < before, fact.fixture.is_(False))
            .order_by(at, fact.id)
            .limit(limit)
        )
        removed = session.scalars(
            delete(fact)
            .where(fact.id.in_(expired))
            .returning(fact.id)
            .execution_options(synchronize_session=False)
        ).all()
        if removed:
            return len(removed)
    return 0


def _prune_packets(session: Session, name: str, limit: int) -> int:
    """Remove packets whose every reception was in the detached day.

    A packet that also has a later reception stays, and the last of its days removes it.
    """
    detached = table(name, column("logical_id")).alias("detached")
    logical_id = detached.c.logical_id
    known = (
        exists().where(LogicalPacketRow.id == logical_id)
        | exists().where(PacketFact.id == logical_id, PacketFact.fixture.is_(False))
        | exists().where(PacketKeyRow.id == logical_id)
    )
    ids = session.scalars(
        select(logical_id)
        .where(
            known,
            ~exists().where(ObservationHistoryRow.logical_id == logical_id),
            ~exists().where(ReceptionFact.packet == logical_id),
        )
        .distinct()
        .order_by(logical_id)
        .limit(limit)
    ).all()
    if not ids:
        return 0
    session.execute(delete(LogicalPacketRow).where(LogicalPacketRow.id.in_(ids)))
    session.execute(delete(PacketKeyRow).where(PacketKeyRow.id.in_(ids)))
    session.execute(delete(PacketFact).where(PacketFact.id.in_(ids), PacketFact.fixture.is_(False)))
    return len(ids)
