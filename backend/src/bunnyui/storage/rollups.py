"""Compute hourly and daily summaries from detail, and keep them current until they are final.

A writer marks each bucket that its change touches in the same transaction. Maintenance then
replaces one bucket at a time. Daily values always come from detail, because an hourly
distinct count cannot be added to another one.

Every function here uses the caller's transaction. The caller must own the projector role,
so that no projection changes detail between a computation and its commit.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from typing import Any

from bunnyui.domain.observations import require_utc, utc_now
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import (
    BUCKETS_PER_DAY,
    FAMILIES,
    MAX_OCCURRENCE,
    ROLLUP_VERSION,
    RSSI_BINS,
    SNR_BINS,
    UNKNOWN_SETTINGS,
    UNRESOLVED_PREFIX,
    UNRESOLVED_SENDER,
    BlockedReason,
    Bucket,
    BucketState,
    Completeness,
    Grain,
    MaintenanceBlocked,
    NodeScope,
    PacketScope,
    RollupFamily,
    RollupSelection,
    SignalBins,
    Suppressed,
    SuppressedReception,
    SuppressedSignal,
    SuppressedTelemetry,
    bucket_start,
    buckets_at,
    day_buckets,
    summary_sender,
)
from bunnyui.domain.workspace import MQTT_HOP
from bunnyui.storage.evidence_tables import (
    EvidenceState,
    LinkFact,
    PacketFact,
    ReceptionFact,
    TelemetryFact,
)
from bunnyui.storage.identity_links import IDENTITY_DIMENSIONS, summary_scopes
from bunnyui.storage.partition_maintenance import partition_days
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.rollup_tables import (
    RollupActiveNodeRow,
    RollupBucketRow,
    RollupCoverageRow,
    RollupPacketRow,
    RollupReceptionRow,
    RollupSignalRow,
    RollupTelemetryRow,
    SuppressedReceptionRow,
    SuppressedSignalRow,
    SuppressedTelemetryRow,
)
from bunnyui.storage.sql_workspace import SqlValue
from sqlalchemy import (
    BigInteger,
    ColumnElement,
    Date,
    DateTime,
    Float,
    Label,
    Select,
    SmallInteger,
    String,
    Subquery,
    and_,
    case,
    cast,
    delete,
    exists,
    func,
    insert,
    literal,
    literal_column,
    or_,
    select,
    text,
    tuple_,
    union_all,
    update,
)
from sqlalchemy.dialects.postgresql import ARRAY, array
from sqlalchemy.dialects.postgresql import insert as upsert
from sqlalchemy.orm import Session

MARK_PAGE = 500
MAX_SEED_DAYS = 31
MAX_READ_ROWS = 1000
MAX_READ_BUCKETS = 2400
# An interval can span a long outage, but detail and open buckets never go back further.
MAX_MARKED_INTERVAL = timedelta(days=100)
# A bucket that still receives records is recomputed at most this often.
REFRESH_AFTER = {Grain.HOURLY: timedelta(minutes=1), Grain.DAILY: timedelta(minutes=5)}

ROLLUP_TABLES = {
    RollupFamily.RECEPTIONS: RollupReceptionRow,
    RollupFamily.SIGNAL: RollupSignalRow,
    RollupFamily.PACKETS: RollupPacketRow,
    RollupFamily.ACTIVE_NODES: RollupActiveNodeRow,
    RollupFamily.TELEMETRY: RollupTelemetryRow,
    RollupFamily.COVERAGE: RollupCoverageRow,
}


@dataclass(frozen=True)
class DirtyMarks:
    """How many buckets will be recomputed, and how many were already final."""

    marked: int = 0
    late: int = 0


@dataclass(frozen=True)
class RollupRecord:
    bucket_start: datetime
    dimensions: dict[str, str]
    measures: dict[str, Any]


@dataclass(frozen=True)
class RollupPage:
    """One page in key order. Pass `after` to the next read, or stop when it is None."""

    records: tuple[RollupRecord, ...]
    after: tuple[str, ...] | None


@dataclass(frozen=True)
class BucketStatus:
    """Whether one bucket's totals can be used. A bucket without a state was never recorded.

    A bucket is current when its totals include every marked change and, once it has closed,
    its complete time.
    """

    start: datetime
    state: BucketState | None
    completeness: Completeness | None
    current: bool
    computed_at: datetime | None
    finalized_at: datetime | None
    late_changes: int


@dataclass(frozen=True)
class RollupBacklog:
    """Closed buckets that wait for computation or for their final state."""

    outdated: int
    open_closed: int
    oldest_open: datetime | None


# Coverage intervals


def _overlaps(start: str, stop: str) -> str:
    """Select the coverage that has an instant in a period. An interval can be one point."""
    return f"since < {stop} AND until >= {start} AND (until > {start} OR since >= {start})"


# Coverage that lies inside a stored change is that change, or cannot be told apart from it.
_INSIDE_CHANGE = (
    "since >= CAST(:since AS timestamptz) AND until >= CAST(:since AS timestamptz) "
    "AND until <= CAST(:until AS timestamptz)"
)
_CHANGED_SOURCES = f"SELECT DISTINCT source_id FROM source_coverage WHERE {_INSIDE_CHANGE}"
_UNCOVERED_DAYS = f"""
SELECT day FROM unnest(CAST(:days AS timestamptz[])) AS day
WHERE NOT EXISTS (
    SELECT 1 FROM source_coverage
    WHERE source_id = :source AND {_overlaps("day", "day + interval '24 hours'")}
        AND NOT (CAST(:stored AS boolean) AND {_INSIDE_CHANGE})
)
"""


# Dirty marks


def mark_dirty(
    session: Session, times: Iterable[datetime], *, record_final_changes: bool = True
) -> DirtyMarks:
    """Mark the hour and day of each changed record's receive time, once per call.

    Callers pass the old and the new time of everything that changed, including every
    counted reception of a packet whose type, identity, or sender changed.
    """
    return _mark(
        session,
        {bucket for at in times for bucket in buckets_at(at)},
        record_final_changes=record_final_changes,
    )


def mark_interval_dirty(
    session: Session, since: datetime, until: datetime, *, source_id: str | None = None
) -> DirtyMarks:
    """Mark every bucket that a changed coverage interval overlaps.

    All hours of one UTC day describe the same sources. A change that gives a source its
    first coverage of a day, or withdraws its last one, therefore marks every stored hour of
    that day. To recognize it, name the source before its coverage is added, or after it is
    withdrawn. Without a name, the added coverage must already be in the session.
    """
    require_utc(since)
    require_utc(until)
    if until < since:
        raise ValueError("a coverage interval cannot end before it starts")
    since = max(since, until - MAX_MARKED_INTERVAL)
    buckets = set(buckets_at(since))
    at = bucket_start(Grain.HOURLY, since) + Grain.HOURLY.length
    while at < until:
        buckets.update(buckets_at(at))
        at += Grain.HOURLY.length
    return _mark(session, buckets | _roster_hours(session, buckets, since, until, source_id))


def _roster_hours(
    session: Session, buckets: set[Bucket], since: datetime, until: datetime, source_id: str | None
) -> set[Bucket]:
    """Name the stored hours of each day on which the set of known sources changes.

    A missing hour needs no mark, because it is computed after it is created. The coverage of
    an expired day is gone, so finding none there shows nothing.
    """
    session.flush()
    floor = session.scalar(select(MaintenanceStateRow.detail_floor))
    days = [
        bucket.start
        for bucket in buckets
        if bucket.grain is Grain.DAILY and (floor is None or bucket.start >= floor)
    ]
    if not days:
        return set()
    values = {"since": since, "until": until}
    sources = (
        [source_id]
        if source_id is not None
        else session.scalars(text(_CHANGED_SOURCES), values).all()
    )
    changed: set[datetime] = set()
    for source in sources:
        uncovered = session.scalars(
            text(_UNCOVERED_DAYS),
            {**values, "source": source, "days": days, "stored": source_id is None},
        )
        changed.update(day.astimezone(UTC) for day in uncovered)
    if not changed:
        return set()
    starts = session.scalars(
        select(RollupBucketRow.bucket_start).where(
            RollupBucketRow.version == ROLLUP_VERSION,
            RollupBucketRow.grain == Grain.HOURLY.value,
            RollupBucketRow.bucket_start >= min(changed),
            RollupBucketRow.bucket_start < max(changed) + Grain.DAILY.length,
        )
    )
    return {
        Bucket(start.astimezone(UTC), Grain.HOURLY)
        for start in starts
        if bucket_start(Grain.DAILY, start) in changed
    }


def _mark(
    session: Session, buckets: set[Bucket], *, record_final_changes: bool = True
) -> DirtyMarks:
    session.flush()
    floor = session.scalar(select(MaintenanceStateRow.detail_floor))
    expired = {bucket for bucket in buckets if floor is not None and bucket.start < floor}
    marked = late = 0
    # One lock order lets two transactions mark the same buckets without a deadlock.
    for page in batched(sorted(buckets - expired), MARK_PAGE, strict=False):
        statement = upsert(RollupBucketRow).values([_new_bucket(bucket) for bucket in page])
        final = RollupBucketRow.state == BucketState.FINAL.value
        states = session.scalars(
            statement.on_conflict_do_update(
                index_elements=["version", "grain", "bucket_start"],
                where=None if record_final_changes else ~final,
                set_={
                    "revision": case(
                        (final, RollupBucketRow.revision), else_=RollupBucketRow.revision + 1
                    ),
                    "late_changes": case(
                        (final, RollupBucketRow.late_changes + 1),
                        else_=RollupBucketRow.late_changes,
                    ),
                },
            ).returning(RollupBucketRow.state)
        ).all()
        late += sum(state == BucketState.FINAL for state in states)
        marked += sum(state == BucketState.OPEN for state in states)
    for bucket in sorted(expired if record_final_changes else ()):
        # Its detail is gone, so a new bucket here could never be computed.
        session.execute(
            update(RollupBucketRow)
            .where(*_is(bucket))
            .values(late_changes=RollupBucketRow.late_changes + 1)
            .execution_options(synchronize_session=False)
        )
        late += 1
    return DirtyMarks(marked, late)


def _new_bucket(bucket: Bucket) -> dict[str, Any]:
    return {
        "version": ROLLUP_VERSION,
        "grain": bucket.grain.value,
        "bucket_start": bucket.start,
        "revision": 1,
        "computed_revision": 0,
        "state": BucketState.OPEN.value,
        "late_changes": 0,
    }


def _is(bucket: Bucket) -> tuple[ColumnElement[bool], ...]:
    return (
        RollupBucketRow.version == ROLLUP_VERSION,
        RollupBucketRow.grain == bucket.grain.value,
        RollupBucketRow.bucket_start == bucket.start,
    )


def ensure_day_buckets(session: Session, days: Iterable[date]) -> int:
    """Create the missing buckets of each day, so that an empty hour also completes."""
    created = 0
    for day in sorted(set(days)):
        inserted = session.scalars(
            upsert(RollupBucketRow)
            .values([_new_bucket(bucket) for bucket in day_buckets(day)])
            .on_conflict_do_nothing(index_elements=["version", "grain", "bucket_start"])
            .returning(RollupBucketRow.bucket_start)
        ).all()
        created += len(inserted)
    return created


def seed_buckets(session: Session, now: datetime) -> int:
    """Give up to 31 days their complete set of buckets, oldest first.

    The days are every stored partition up to today and every day since the last call.
    After an outage, a day without a partition is therefore still recorded as empty.
    """
    today = now.astimezone(UTC).date()
    state = session.get(MaintenanceStateRow, 1, with_for_update=True)
    if state is None:
        raise RuntimeError("maintenance state is missing")
    floor = state.detail_floor.date() if state.detail_floor is not None else date.min
    days = {day for day in partition_days(session) if day <= today}
    if state.seeded_through is not None:
        elapsed = (today - state.seeded_through).days
        days.update(state.seeded_through + timedelta(days=offset + 1) for offset in range(elapsed))
    else:
        days.add(today)
    days = {day for day in days if day >= floor}
    if not days:
        return 0
    day = cast(func.timezone("UTC", RollupBucketRow.bucket_start), Date)
    complete = session.scalars(
        select(day)
        .where(
            RollupBucketRow.version == ROLLUP_VERSION,
            RollupBucketRow.bucket_start >= day_buckets(min(days))[0].start,
        )
        .group_by(literal_column("1"))
        .having(func.count() >= BUCKETS_PER_DAY)
    )
    missing = sorted(days - set(complete))
    created = ensure_day_buckets(session, missing[:MAX_SEED_DAYS])
    if len(missing) <= MAX_SEED_DAYS:
        state.seeded_through = max(today, state.seeded_through or today)
    session.flush()
    return created


# Recomputation and finalization


def _outdated(now: datetime) -> ColumnElement[bool]:
    """Select the open buckets whose totals lack a marked change or a part of their time.

    A bucket that was computed while it was in progress measured only the time until then,
    so it needs one more computation after it closes, even if nothing marks it again.
    """
    return and_(
        RollupBucketRow.state == literal_column("'open'"),
        or_(
            RollupBucketRow.revision > RollupBucketRow.computed_revision,
            *(
                and_(
                    RollupBucketRow.grain == grain.value,
                    RollupBucketRow.bucket_start <= now - grain.length,
                    RollupBucketRow.computed_at - RollupBucketRow.bucket_start < grain.length,
                )
                for grain in Grain
            ),
        ),
    )


def recompute_next(session: Session, now: datetime) -> Bucket | None:
    """Replace the oldest outdated bucket that was not computed very recently."""
    due = or_(
        RollupBucketRow.computed_at.is_(None),
        *(
            and_(
                RollupBucketRow.grain == grain.value,
                RollupBucketRow.computed_at <= now - REFRESH_AFTER[grain],
            )
            for grain in Grain
        ),
    )
    row = session.scalar(
        select(RollupBucketRow)
        .where(
            RollupBucketRow.version == ROLLUP_VERSION,
            _outdated(now),
            RollupBucketRow.bucket_start <= now,
            due,
        )
        .order_by(RollupBucketRow.bucket_start, RollupBucketRow.grain)
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return _recompute(session, row, now) if row is not None else None


def finalize_next(session: Session, now: datetime) -> Bucket | None:
    """Compute the oldest settled bucket once more, and make it final.

    The last computation shares the finalizing transaction. A final bucket therefore
    includes every committed change, even one that nobody marked.
    """
    settled = session.scalar(select(MaintenanceStateRow.settled_floor))
    if settled is None:
        raise MaintenanceBlocked(BlockedReason.NOT_SETTLED)
    settled = min(settled, now - ROLLUP_FINAL_DELAY)
    row = session.scalar(
        select(RollupBucketRow)
        .where(
            RollupBucketRow.version == ROLLUP_VERSION,
            RollupBucketRow.state == literal_column("'open'"),
            or_(
                *(
                    and_(
                        RollupBucketRow.grain == grain.value,
                        RollupBucketRow.bucket_start <= settled - grain.length,
                    )
                    for grain in Grain
                )
            ),
        )
        .order_by(RollupBucketRow.bucket_start, RollupBucketRow.grain)
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return None
    bucket = _recompute(session, row, now)
    row.state, row.finalized_at = BucketState.FINAL.value, now
    session.flush()
    return bucket


def _recompute(session: Session, row: RollupBucketRow, now: datetime) -> Bucket:
    bucket = Bucket(row.bucket_start.astimezone(UTC), Grain(row.grain))
    _require_evidence(session, bucket)
    for table in ROLLUP_TABLES.values():
        session.execute(
            delete(table)
            .where(
                table.version == ROLLUP_VERSION,
                table.grain == bucket.grain.value,
                table.bucket_start == bucket.start,
            )
            .execution_options(synchronize_session=False)
        )
    _insert_receptions(session, bucket)
    _insert_signal(session, bucket)
    _insert_packets(session, bucket)
    _insert_active_nodes(session, bucket)
    _insert_telemetry(session, bucket)
    _insert_coverage(session, bucket, now)
    row.computed_revision, row.computed_at = row.revision, now
    row.completeness = _completeness(session, bucket).value
    session.flush()
    return bucket


def _require_evidence(session: Session, bucket: Bucket) -> None:
    """Refuse to replace totals while the evidence tables cannot support them."""
    if not session.scalar(select(EvidenceState.ready)):
        raise MaintenanceBlocked(BlockedReason.EVIDENCE_NOT_READY)
    orphan = session.scalar(
        select(ReceptionFact.id)
        .where(*_counted(bucket), ~exists().where(PacketFact.id == ReceptionFact.packet))
        .limit(1)
    )
    if orphan is not None:
        raise MaintenanceBlocked(BlockedReason.EVIDENCE_INCOMPLETE)


def _key(bucket: Bucket) -> tuple[ColumnElement[Any], ...]:
    return (
        literal(ROLLUP_VERSION, SmallInteger()),
        literal(bucket.grain.value, String(10)),
        literal(bucket.start, DateTime(timezone=True)),
    )


_KEY = ("version", "grain", "bucket_start")


def _counted(bucket: Bucket) -> tuple[ColumnElement[bool], ...]:
    return (
        ReceptionFact.received_at >= bucket.start,
        ReceptionFact.received_at < bucket.end,
        ReceptionFact.counts_as_traffic.is_(True),
        # Fixture evidence is never collected traffic.
        ReceptionFact.fixture.is_(False),
    )


def _sender() -> Label[str]:
    unresolved = PacketFact.sender.startswith(UNRESOLVED_PREFIX, autoescape=True)
    return case((unresolved, literal(UNRESOLVED_SENDER, String())), else_=PacketFact.sender).label(
        "sender"
    )


def _measures(family: RollupFamily) -> tuple[str, ...]:
    return tuple(measure.name for measure in FAMILIES[family].measures)


def _insert_receptions(session: Session, bucket: Bucket) -> None:
    held = SuppressedReceptionRow
    names = FAMILIES[RollupFamily.RECEPTIONS].scopes[None]
    rows = union_all(
        select(
            PacketFact.network_id,
            PacketFact.protocol,
            ReceptionFact.source_id,
            ReceptionFact.connection,
            _sender(),
            literal(1, BigInteger()).label("receptions"),
        )
        .join(PacketFact, PacketFact.id == ReceptionFact.packet)
        .where(*_counted(bucket)),
        select(
            held.network_id,
            held.protocol,
            held.source_id,
            held.connection,
            held.sender,
            held.receptions,
        ).where(held.bucket_start >= bucket.start, held.bucket_start < bucket.end),
    ).subquery()
    dimensions = [rows.c[name] for name in names]
    session.execute(
        insert(RollupReceptionRow).from_select(
            [*_KEY, *names, "receptions"],
            select(*_key(bucket), *dimensions, func.sum(rows.c.receptions)).group_by(*dimensions),
        )
    )


def _bin_number(value: SqlValue, bins: SignalBins) -> ColumnElement[int]:
    """Number the bins from zero, as SignalBins.index does. An unknown value has no bin."""
    return func.width_bucket(
        cast(value, Float(53)),
        cast(literal(bins.lower), Float(53)),
        cast(literal(bins.upper), Float(53)),
        literal(bins.interior),
    )


def _signal_columns(rows: Subquery, name: str, bins: SignalBins) -> tuple[ColumnElement[Any], ...]:
    value, number = rows.c[name], rows.c[f"{name}_bin"]
    counts = [
        func.count().filter(number == literal_column(str(index))) for index in range(bins.size)
    ]
    return (
        func.count(value).label(f"{name}_count"),
        func.sum(value).label(f"{name}_sum"),
        func.min(value).label(f"{name}_min"),
        func.max(value).label(f"{name}_max"),
        cast(array(counts), ARRAY(BigInteger)).label(f"{name}_bins"),
    )


def _combined_signal(rows: Subquery, name: str, bins: SignalBins) -> tuple[ColumnElement[Any], ...]:
    stored = rows.c[f"{name}_bins"]
    # PostgreSQL arrays start at one.
    counts = [func.sum(stored[index + 1]) for index in range(bins.size)]
    return (
        func.sum(rows.c[f"{name}_count"]),
        func.sum(rows.c[f"{name}_sum"]),
        func.min(rows.c[f"{name}_min"]),
        func.max(rows.c[f"{name}_max"]),
        cast(array(counts), ARRAY(BigInteger)),
    )


def _insert_signal(session: Session, bucket: Bucket) -> None:
    """Summarize link evidence, which already holds one sample per receiver and report."""
    held = SuppressedSignalRow
    names = FAMILIES[RollupFamily.SIGNAL].scopes[None]
    measures = _measures(RollupFamily.SIGNAL)
    samples = (
        select(
            LinkFact.network_id,
            LinkFact.source_id,
            LinkFact.receiver,
            LinkFact.transmitter.label("heard"),
            LinkFact.evidence,
            literal(UNKNOWN_SETTINGS, String()).label("settings_revision"),
            LinkFact.snr_db.label("snr"),
            _bin_number(LinkFact.snr_db, SNR_BINS).label("snr_bin"),
            LinkFact.rssi_dbm.label("rssi"),
            _bin_number(LinkFact.rssi_dbm, RSSI_BINS).label("rssi_bin"),
        )
        .where(
            LinkFact.observed_at >= bucket.start,
            LinkFact.observed_at < bucket.end,
            LinkFact.fixture.is_(False),
            LinkFact.evidence != MQTT_HOP,
        )
        .subquery()
    )
    dimensions = [samples.c[name] for name in names]
    detail = select(
        *dimensions,
        func.count().label("samples"),
        *_signal_columns(samples, "snr", SNR_BINS),
        *_signal_columns(samples, "rssi", RSSI_BINS),
    ).group_by(*dimensions)
    suppressed = select(
        *(getattr(held, name) for name in names), *(getattr(held, name) for name in measures)
    ).where(held.bucket_start >= bucket.start, held.bucket_start < bucket.end)
    rows = union_all(detail, suppressed).subquery()
    dimensions = [rows.c[name] for name in names]
    session.execute(
        insert(RollupSignalRow).from_select(
            [*_KEY, *names, *measures],
            select(
                *_key(bucket),
                *dimensions,
                func.sum(rows.c.samples),
                *_combined_signal(rows, "snr", SNR_BINS),
                *_combined_signal(rows, "rssi", RSSI_BINS),
            ).group_by(*dimensions),
        )
    )


def _insert_packets(session: Session, bucket: Bucket) -> None:
    """Count each logical packet once in each of the four fixed scopes."""
    packets = (
        select(PacketFact.network_id, PacketFact.packet_type, _sender())
        .where(PacketFact.id.in_(select(ReceptionFact.packet).where(*_counted(bucket))))
        .cte("packets")
    )
    network, packet_type, sender = packets.c.network_id, packets.c.packet_type, packets.c.sender

    def scope(name: PacketScope, columns: dict[str, ColumnElement[Any]]) -> Select[Any]:
        dimensions = [
            columns.get(field, literal("", String())).label(field)
            for field in ("network_id", "packet_type", "sender")
        ]
        statement: Select[Any] = select(
            *_key(bucket), literal(name.value, String()), *dimensions, func.count()
        ).select_from(packets)
        if columns:
            return statement.group_by(*columns.values())
        # Without a grouping, an empty bucket would still produce one row with zero.
        return statement.having(func.count() > 0)

    session.execute(
        insert(RollupPacketRow).from_select(
            [*_KEY, "scope", "network_id", "packet_type", "sender", "packets"],
            union_all(
                scope(PacketScope.ALL, {}),
                scope(PacketScope.NETWORK, {"network_id": network}),
                scope(
                    PacketScope.NETWORK_TYPE, {"network_id": network, "packet_type": packet_type}
                ),
                scope(PacketScope.SENDER, {"sender": sender}),
            ),
        )
    )


def _insert_active_nodes(session: Session, bucket: Bucket) -> None:
    """Count established senders whose reception shows that they were active."""
    nodes = (
        select(PacketFact.network_id, PacketFact.sender)
        .join(ReceptionFact, ReceptionFact.packet == PacketFact.id)
        .where(
            *_counted(bucket),
            ReceptionFact.updates_sender_last_heard.is_(True),
            ~PacketFact.sender.startswith(UNRESOLVED_PREFIX, autoescape=True),
        )
        .distinct()
        .cte("nodes")
    )
    session.execute(
        insert(RollupActiveNodeRow).from_select(
            [*_KEY, "scope", "network_id", "nodes"],
            union_all(
                select(
                    *_key(bucket),
                    literal(NodeScope.ALL.value, String()),
                    literal("", String()),
                    func.count(nodes.c.sender.distinct()),
                ).having(func.count() > 0),
                select(
                    *_key(bucket),
                    literal(NodeScope.NETWORK.value, String()),
                    nodes.c.network_id,
                    func.count(),
                ).group_by(nodes.c.network_id),
            ),
        )
    )


def _insert_telemetry(session: Session, bucket: Bucket) -> None:
    """Sample each packet's metric once, in the bucket of its first counted report."""
    held = SuppressedTelemetryRow
    names = FAMILIES[RollupFamily.TELEMETRY].scopes[None]
    measures = _measures(RollupFamily.TELEMETRY)
    subject = func.coalesce(TelemetryFact.packet, literal("fact:", String()) + TelemetryFact.id)
    reports = (
        select(
            TelemetryFact.network_id,
            TelemetryFact.node_id,
            TelemetryFact.metric,
            TelemetryFact.value,
            TelemetryFact.unit,
            TelemetryFact.received_at,
            func.row_number()
            .over(
                partition_by=(subject, TelemetryFact.node_id, TelemetryFact.metric),
                order_by=(TelemetryFact.received_at, TelemetryFact.receipt_id, TelemetryFact.id),
            )
            .label("place"),
        )
        .where(
            # The first report of an occurrence can be in the previous bucket.
            TelemetryFact.received_at >= bucket.start - MAX_OCCURRENCE,
            TelemetryFact.received_at < bucket.end,
            TelemetryFact.counts_as_traffic.is_(True),
            TelemetryFact.fixture.is_(False),
        )
        .subquery()
    )
    detail = select(
        *(reports.c[name] for name in names),
        literal(1, BigInteger()).label("samples"),
        reports.c.value.label("value_sum"),
        reports.c.value.label("value_min"),
        reports.c.value.label("value_max"),
        reports.c.unit,
    ).where(reports.c.place == 1, reports.c.received_at >= bucket.start)
    suppressed = select(
        *(getattr(held, name) for name in names), *(getattr(held, name) for name in measures)
    ).where(held.bucket_start >= bucket.start, held.bucket_start < bucket.end)
    rows = union_all(detail, suppressed).subquery()
    dimensions = [rows.c[name] for name in names]
    # A stored counter without a unit already combines different ones.
    one_unit = and_(
        func.min(rows.c.unit) == func.max(rows.c.unit), func.count(rows.c.unit) == func.count()
    )
    session.execute(
        insert(RollupTelemetryRow).from_select(
            [*_KEY, *names, *measures],
            select(
                *_key(bucket),
                *dimensions,
                func.sum(rows.c.samples),
                func.sum(rows.c.value_sum),
                func.min(rows.c.value_min),
                func.max(rows.c.value_max),
                case((one_unit, func.min(rows.c.unit))),
            ).group_by(*dimensions),
        )
    )


def _microseconds(periods: str) -> str:
    return (
        "(SELECT CAST(coalesce(sum(extract(epoch FROM upper(part) - lower(part)) * 1000000), 0) "
        f"AS bigint) FROM unnest({periods}) AS part)"
    )


_MEASURED = (
    "tstzmultirange(tstzrange(CAST(:start AS timestamptz), CAST(:stop AS timestamptz), '[)'))"
)
# A gap outranks a limit, then uncertainty, then a connection. No instant counts twice, and
# a recorded loss never counts as connected time. Every source with coverage on the UTC day
# has a row in each of its buckets, so that the hours add up to the day.
_COVERAGE = f"""
WITH roster AS (
    SELECT DISTINCT source_id FROM source_coverage
    WHERE {_overlaps("CAST(:day_start AS timestamptz)", "CAST(:day_stop AS timestamptz)")}
), clipped AS (
    SELECT source_id, kind, state, since, dropped_count,
        tstzrange(greatest(since, CAST(:start AS timestamptz)),
            least(until, CAST(:stop AS timestamptz)), '[)') AS period
    FROM source_coverage
    WHERE {_overlaps("CAST(:start AS timestamptz)", "CAST(:stop AS timestamptz)")}
), united AS (
    SELECT source_id,
        coalesce(range_agg(period) FILTER (WHERE state = 'gap'), '{{}}') AS gap,
        coalesce(range_agg(period) FILTER (WHERE state = 'limited'), '{{}}') AS limited,
        coalesce(range_agg(period) FILTER (WHERE state = 'unknown'), '{{}}') AS uncertain,
        coalesce(range_agg(period) FILTER (WHERE state = 'connected'), '{{}}') AS connected,
        coalesce(range_agg(period) FILTER (WHERE kind = 'loss'), '{{}}') AS loss,
        coalesce(range_agg(period), '{{}}') AS recorded,
        coalesce(sum(dropped_count) FILTER (WHERE since >= CAST(:start AS timestamptz)), 0)
            AS dropped
    FROM roster LEFT JOIN clipped USING (source_id) GROUP BY source_id
)
INSERT INTO rollup_coverage (version, grain, bucket_start, source_id, connected_us, limited_us,
    gap_us, unknown_us, unrecorded_us, loss_us, dropped_count)
SELECT CAST(:version AS smallint), CAST(:grain AS varchar), CAST(:start AS timestamptz), source_id,
    {_microseconds("connected - gap - limited - uncertain")},
    {_microseconds("limited - gap")},
    {_microseconds("gap")},
    {_microseconds("uncertain - gap - limited")},
    {_microseconds(f"{_MEASURED} - recorded")},
    {_microseconds("loss")},
    CAST(dropped AS bigint)
FROM united
"""


def _insert_coverage(session: Session, bucket: Bucket, now: datetime) -> None:
    """Measure the part of the bucket that has passed, from the union of its intervals."""
    stop = min(bucket.end, now)
    if stop <= bucket.start:
        return
    day = bucket_start(Grain.DAILY, bucket.start)
    session.execute(
        text(_COVERAGE),
        {
            "day_start": day,
            "day_stop": day + Grain.DAILY.length,
            "start": bucket.start,
            "stop": stop,
            "version": ROLLUP_VERSION,
            "grain": bucket.grain.value,
        },
    )


def _completeness(session: Session, bucket: Bucket) -> Completeness:
    lost = select(RollupCoverageRow.source_id).where(
        RollupCoverageRow.version == ROLLUP_VERSION,
        RollupCoverageRow.grain == bucket.grain.value,
        RollupCoverageRow.bucket_start == bucket.start,
        or_(RollupCoverageRow.loss_us > 0, RollupCoverageRow.dropped_count > 0),
    )
    if session.scalar(lost.limit(1)) is not None:
        return Completeness.LOSS_RECORDED
    for held in (SuppressedReceptionRow, SuppressedSignalRow, SuppressedTelemetryRow):
        limited = select(held.bucket_start).where(
            held.bucket_start >= bucket.start, held.bucket_start < bucket.end
        )
        if session.scalar(limited.limit(1)) is not None:
            return Completeness.DETAIL_LIMITED
    return Completeness.COMPLETE


# Counters for detail that storage pressure omitted


def retains_packet_in_hour(session: Session, packet: str, received_at: datetime) -> bool:
    """Report whether a duplicate's detail can be omitted without changing a distinct count."""
    hour = Bucket(bucket_start(Grain.HOURLY, received_at), Grain.HOURLY)
    return (
        session.scalar(
            select(ReceptionFact.id).where(*_counted(hour), ReceptionFact.packet == packet).limit(1)
        )
        is not None
    )


def record_suppressed(session: Session, item: Suppressed) -> bool:
    """Count one omitted record in the transaction that finishes its receipt.

    That transaction runs once for each receipt, so no record is counted twice. A final
    bucket cannot change, and it counts the record as a late change instead.
    """
    at = item.observed_at if isinstance(item, SuppressedSignal) else item.received_at
    if mark_dirty(session, (at,)).late:
        return False
    hour = bucket_start(Grain.HOURLY, at)
    if isinstance(item, SuppressedReception):
        _hold_reception(session, hour, item)
    elif isinstance(item, SuppressedSignal):
        _hold_signal(session, hour, item)
    else:
        _hold_telemetry(session, hour, item)
    session.flush()
    return True


def _hold_telemetry(session: Session, hour: datetime, item: SuppressedTelemetry) -> None:
    key = {
        "bucket_start": hour,
        "network_id": item.network_id,
        "node_id": item.node_id,
        "metric": item.metric,
    }
    row = session.get(SuppressedTelemetryRow, key, with_for_update=True)
    if row is None:
        session.add(
            SuppressedTelemetryRow(
                **key,
                samples=1,
                value_sum=item.value,
                value_min=item.value,
                value_max=item.value,
                unit=item.unit,
            )
        )
        return
    row.samples += 1
    row.value_sum += item.value
    row.value_min = min(row.value_min, item.value)
    row.value_max = max(row.value_max, item.value)
    row.unit = row.unit if row.unit == item.unit else None


def _hold_reception(session: Session, hour: datetime, item: SuppressedReception) -> None:
    key = {
        "bucket_start": hour,
        "network_id": item.network_id,
        "protocol": item.protocol,
        "source_id": item.source_id,
        "connection": item.connection,
        "sender": summary_sender(item.sender),
    }
    row = session.get(SuppressedReceptionRow, key, with_for_update=True)
    if row is None:
        session.add(SuppressedReceptionRow(**key, receptions=1))
    else:
        row.receptions += 1


def _hold_signal(session: Session, hour: datetime, item: SuppressedSignal) -> None:
    key = {
        "bucket_start": hour,
        "network_id": item.network_id,
        "source_id": item.source_id,
        "receiver": item.receiver,
        "heard": item.heard,
        "evidence": item.evidence,
        "settings_revision": UNKNOWN_SETTINGS,
    }
    row = session.get(SuppressedSignalRow, key, with_for_update=True)
    if row is None:
        row = SuppressedSignalRow(
            **key,
            samples=0,
            snr_count=0,
            snr_bins=[0] * SNR_BINS.size,
            rssi_count=0,
            rssi_bins=[0] * RSSI_BINS.size,
        )
        session.add(row)
    row.samples += 1
    if (snr := item.snr_db) is not None:
        row.snr_count += 1
        row.snr_sum = (row.snr_sum or 0.0) + snr
        row.snr_min = snr if row.snr_min is None else min(row.snr_min, snr)
        row.snr_max = snr if row.snr_max is None else max(row.snr_max, snr)
        row.snr_bins = _incremented(row.snr_bins, SNR_BINS.index(snr))
    if (rssi := item.rssi_dbm) is not None:
        row.rssi_count += 1
        row.rssi_sum = (row.rssi_sum or 0.0) + rssi
        row.rssi_min = rssi if row.rssi_min is None else min(row.rssi_min, rssi)
        row.rssi_max = rssi if row.rssi_max is None else max(row.rssi_max, rssi)
        row.rssi_bins = _incremented(row.rssi_bins, RSSI_BINS.index(rssi))


def _incremented(bins: list[int], index: int) -> list[int]:
    # The ORM does not notice a change inside a stored array.
    return [count + (position == index) for position, count in enumerate(bins)]


# Reads


def read_rollups(
    session: Session,
    selection: RollupSelection,
    *,
    limit: int = MAX_READ_ROWS,
    after: tuple[str, ...] | None = None,
) -> RollupPage:
    """Read one page of a validated selection. Values are stored totals, never estimates."""
    if not 1 <= limit <= MAX_READ_ROWS:
        raise ValueError("a rollup page must contain between 1 and 1000 rows")
    table = ROLLUP_TABLES[selection.family].__table__
    definition = FAMILIES[selection.family]
    order = [table.c.bucket_start, *(table.c[name] for name in selection.dimensions)]
    measures = [table.c[measure.name] for measure in definition.measures]
    identities = {
        scope.selected_node_id: scope.members
        for scope in summary_scopes(session, selection.filters)
    }
    statement = select(*order, *measures).where(
        table.c.version == ROLLUP_VERSION,
        table.c.grain == selection.grain.value,
        table.c.bucket_start >= selection.since,
        table.c.bucket_start < selection.until,
        *(
            table.c[name].in_(identities[value])
            if name in IDENTITY_DIMENSIONS and value in identities
            else table.c[name] == value
            for name, value in selection.filters
        ),
    )
    if definition.scoped:
        statement = statement.where(table.c.scope == selection.scope)
    if after is not None:
        if len(after) != len(order):
            raise ValueError("the page position belongs to another rollup selection")
        bound = (
            literal(datetime.fromisoformat(after[0]), DateTime(timezone=True)),
            *(literal(value, String()) for value in after[1:]),
        )
        statement = statement.where(tuple_(*order) > tuple_(*bound))
    rows = session.execute(statement.order_by(*order).limit(limit + 1)).all()
    records = tuple(
        RollupRecord(
            row[0],
            dict(zip(selection.dimensions, row[1 : len(order)], strict=True)),
            {
                measure.name: value
                for measure, value in zip(definition.measures, row[len(order) :], strict=True)
            },
        )
        for row in rows[:limit]
    )
    if len(rows) <= limit:
        return RollupPage(records, None)
    last = records[-1]
    return RollupPage(records, (last.bucket_start.isoformat(), *last.dimensions.values()))


def read_bucket_status(
    session: Session,
    grain: Grain,
    since: datetime,
    until: datetime,
    *,
    now: datetime | None = None,
) -> tuple[BucketStatus, ...]:
    """Describe every bucket in a range, including each one that was never recorded.

    `now` decides which buckets have closed. Without it, the service clock does.
    """
    if bucket_start(grain, since) != since or bucket_start(grain, until) != until:
        raise ValueError("a rollup range must start and end on bucket boundaries")
    count = (until - since) // grain.length
    if not 1 <= count <= MAX_READ_BUCKETS:
        raise ValueError("a bucket status range must contain between 1 and 2400 buckets")
    outdated = _outdated(now if now is not None else utc_now())
    rows = {
        row.bucket_start: _status(row, current=not stale)
        for row, stale in session.execute(
            select(RollupBucketRow, outdated).where(
                RollupBucketRow.version == ROLLUP_VERSION,
                RollupBucketRow.grain == grain.value,
                RollupBucketRow.bucket_start >= since,
                RollupBucketRow.bucket_start < until,
            )
        )
    }
    return tuple(
        rows.get(at, BucketStatus(at, None, None, False, None, None, 0))
        for at in (since + index * grain.length for index in range(count))
    )


def _status(row: RollupBucketRow, *, current: bool) -> BucketStatus:
    return BucketStatus(
        row.bucket_start.astimezone(UTC),
        BucketState(row.state),
        Completeness(row.completeness) if row.completeness is not None else None,
        current,
        row.computed_at,
        row.finalized_at,
        row.late_changes,
    )


def read_backlog(session: Session, now: datetime) -> RollupBacklog:
    closed = and_(
        RollupBucketRow.version == ROLLUP_VERSION,
        RollupBucketRow.state == literal_column("'open'"),
        RollupBucketRow.bucket_start < bucket_start(Grain.HOURLY, now),
        or_(
            RollupBucketRow.grain == Grain.HOURLY.value,
            RollupBucketRow.bucket_start < bucket_start(Grain.DAILY, now),
        ),
    )
    outdated, waiting, oldest = session.execute(
        select(
            func.count().filter(_outdated(now)),
            func.count(),
            func.min(RollupBucketRow.bucket_start),
        ).where(closed)
    ).one()
    return RollupBacklog(outdated, waiting, oldest)


def day_is_final(session: Session, day: date) -> bool:
    """Report whether all 25 current buckets that depend on one day of detail are final."""
    buckets = day_buckets(day)
    final = session.scalar(
        select(func.count())
        .select_from(RollupBucketRow)
        .where(
            RollupBucketRow.version == ROLLUP_VERSION,
            RollupBucketRow.state == BucketState.FINAL.value,
            tuple_(RollupBucketRow.grain, RollupBucketRow.bucket_start).in_(
                [(bucket.grain.value, bucket.start) for bucket in buckets]
            ),
        )
    )
    return final == BUCKETS_PER_DAY
