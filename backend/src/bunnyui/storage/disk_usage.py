"""Measure storage, and keep the policy decision that is in effect.

The thresholds belong to `bunnyui.domain.retention`. This module supplies measurements to
them. A failed measurement never clears a restriction: its last known value stays in use,
and the status names it as unknown.
"""

import os
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from bunnyui.domain.observations import require_utc, utc_now
from bunnyui.domain.retention import (
    StoragePolicy,
    StoragePressure,
    StorageStage,
    StorageUsage,
    pressure_for_stage,
    storage_pressure,
)
from bunnyui.domain.rollups import Grain, bucket_start
from bunnyui.storage.database import sqlstate
from bunnyui.storage.ingest_tables import ingestion_identity
from bunnyui.storage.retention_tables import (
    StoragePolicyRow,
    StoragePressureRow,
    StorageSampleRow,
    StorageTransitionRow,
)
from bunnyui.storage.rollups import DirtyMarks, mark_interval_dirty
from bunnyui.storage.source_tables import SourceCoverageRow
from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

GROWTH_DAYS = 14
_DATABASE_SIZE = "SELECT pg_database_size(current_database())"
_WAL_SIZE = "SELECT CAST(coalesce(sum(size), 0) AS bigint) FROM pg_ls_waldir()"
# Missing privilege, missing file, lock timeout, and statement timeout.
_PROBE_ERRORS = {"42501", "58P01", "55P03", "57014"}


@dataclass(frozen=True)
class StorageProbe:
    """One round of measurements. None means that a measurement failed."""

    measured_at: datetime
    database_bytes: int | None
    wal_bytes: int | None
    free_bytes: int | None

    @property
    def unknown(self) -> tuple[str, ...]:
        values = {
            "database": self.database_bytes,
            "wal": self.wal_bytes,
            "free_space": self.free_bytes,
        }
        return tuple(name for name, value in values.items() if value is None)


@dataclass(frozen=True)
class StorageTransition:
    occurred_at: datetime
    from_stage: StorageStage
    to_stage: StorageStage


@dataclass(frozen=True)
class StorageStatus:
    """The decision in effect, with the measurements that support it."""

    pressure: StoragePressure
    policy: StoragePolicy
    policy_revision: int
    checked_at: datetime | None
    changed_at: datetime | None
    database_bytes: int | None
    wal_bytes: int | None
    free_bytes: int | None
    unknown_probes: tuple[str, ...]


class StoragePolicyConflict(ValueError):
    """The policy changed after the caller read it."""


def free_space(path: Path | None) -> int | None:
    """Read the space available to an ordinary process from a read-only mount.

    The path comes from process configuration, never from a request.
    """
    if path is None:
        return None
    try:
        usage = os.statvfs(path)
    except OSError:
        return None
    return usage.f_bavail * usage.f_frsize


def probe_storage(session: Session, path: Path | None, now: datetime) -> StorageProbe:
    require_utc(now)
    return StorageProbe(
        now, _size(session, _DATABASE_SIZE), _size(session, _WAL_SIZE), free_space(path)
    )


def _size(session: Session, statement: str) -> int | None:
    try:
        # A failure inside the savepoint leaves the other measurements usable.
        with session.begin_nested():
            return int(session.execute(text(statement)).scalar_one())
    except DBAPIError as error:
        if error.connection_invalidated or sqlstate(error) not in _PROBE_ERRORS:
            raise
        return None


def record_probe(session: Session, probe: StorageProbe) -> StorageTransition | None:
    """Decide from this probe, store the decision, and return a change of stage."""
    policy, revision = read_policy(session, lock=True)
    row = session.get(StoragePressureRow, 1, with_for_update=True, populate_existing=True)
    previous = StorageStage(row.stage) if row is not None else StorageStage.UNKNOWN
    database, wal, free = probe.database_bytes, probe.wal_bytes, probe.free_bytes
    if row is not None:
        database = row.database_bytes if database is None else database
        wal = row.wal_bytes if wal is None else wal
        free = row.free_bytes if free is None else free
    pressure = _decide(policy, probe.measured_at, database, wal, free, probe.unknown, previous)
    if row is None:
        row = StoragePressureRow(id=1, changed_at=probe.measured_at)
        session.add(row)
    row.stage, row.policy_revision, row.checked_at = pressure.stage, revision, probe.measured_at
    row.database_bytes, row.wal_bytes, row.free_bytes = database, wal, free
    row.unknown_probes = list(probe.unknown)
    if probe.database_bytes is not None and probe.wal_bytes is not None:
        _sample(session, probe.measured_at, probe.database_bytes + probe.wal_bytes)
    if pressure.stage == previous:
        session.flush()
        return None
    row.changed_at = probe.measured_at
    _transition(session, row, previous, probe.measured_at)
    session.flush()
    return StorageTransition(probe.measured_at, previous, pressure.stage)


def _transition(
    session: Session, row: StoragePressureRow, previous: StorageStage, at: datetime
) -> None:
    session.add(
        StorageTransitionRow(
            id=uuid4(),
            occurred_at=at,
            from_stage=previous.value,
            to_stage=row.stage,
            policy_revision=row.policy_revision,
            stored_bytes=row.database_bytes + row.wal_bytes
            if row.database_bytes is not None and row.wal_bytes is not None
            else None,
            free_bytes=row.free_bytes,
        )
    )


def _decide(
    policy: StoragePolicy,
    at: datetime,
    database: int | None,
    wal: int | None,
    free: int | None,
    unknown: tuple[str, ...],
    previous: StorageStage | None = None,
) -> StoragePressure:
    """Apply the policy to the last known values, without reporting a false normal.

    One known size is still a lower bound, so it can raise the stage by itself.

    A stored size can have grown since its last known value, so while its probe fails, the
    previous restriction stays. A size that was never known did not cause that restriction.
    Free space needs no such rule. Its last known value either breaches the reserve here
    again, or it did not cause the restriction.
    """
    usage = StorageUsage(at, database or 0, wal or 0, free)
    stage = storage_pressure(policy, usage).stage
    outdated_size = ("database" in unknown and database is not None) or (
        "wal" in unknown and wal is not None
    )
    if previous is not None and outdated_size and _severity(previous) > _severity(stage):
        stage = previous
    elif unknown and stage == StorageStage.NORMAL:
        return storage_pressure(policy, None)
    return pressure_for_stage(
        stage, free_space_known="free_space" not in unknown and free is not None
    )


def _severity(stage: StorageStage) -> int:
    return {
        StorageStage.UNKNOWN: 0,
        StorageStage.NORMAL: 0,
        StorageStage.WARNING: 1,
        StorageStage.RAW_LIMITED: 2,
        StorageStage.DETAIL_LIMITED: 3,
        StorageStage.STOPPED: 4,
    }[stage]


def _sample(session: Session, at: datetime, stored_bytes: int) -> None:
    values = {"measured_at": at, "stored_bytes": stored_bytes}
    session.execute(
        insert(StorageSampleRow)
        .values(day=at.astimezone(UTC).date(), **values)
        .on_conflict_do_update(index_elements=[StorageSampleRow.day], set_=values)
    )


def read_policy(session: Session, *, lock: bool = False) -> tuple[StoragePolicy, int]:
    row = session.get(StoragePolicyRow, 1, with_for_update=lock, populate_existing=True)
    if row is None:
        raise RuntimeError("storage policy is missing")
    return StoragePolicy(row.limit_bytes, row.minimum_free_bytes), row.revision


def save_policy(session: Session, policy: StoragePolicy, expected_revision: int) -> int:
    """Replace the policy and apply it to known measurements without refreshing their age."""
    row = session.get(StoragePolicyRow, 1, with_for_update=True, populate_existing=True)
    if row is None:
        raise RuntimeError("storage policy is missing")
    if row.revision != expected_revision:
        raise StoragePolicyConflict("the storage policy has another revision")
    row.limit_bytes, row.minimum_free_bytes = policy.limit_bytes, policy.minimum_free_bytes
    row.revision += 1
    session.flush()
    pressure = session.get(StoragePressureRow, 1, with_for_update=True, populate_existing=True)
    if pressure is not None:
        previous = StorageStage(pressure.stage)
        decision = _decide(
            policy,
            pressure.checked_at.astimezone(UTC),
            pressure.database_bytes,
            pressure.wal_bytes,
            pressure.free_bytes,
            tuple(pressure.unknown_probes),
            previous,
        )
        pressure.policy_revision = row.revision
        pressure.stage = decision.stage.value
        if previous != decision.stage:
            pressure.changed_at = utc_now()
            _transition(session, pressure, previous, pressure.changed_at)
    session.flush()
    return row.revision


def read_storage_status(session: Session) -> StorageStatus:
    """Return the stored decision. Admission reads it without measuring anything."""
    policy, revision = read_policy(session)
    row = session.get(StoragePressureRow, 1, populate_existing=True)
    if row is None:
        unknown = ("database", "wal", "free_space")
        pressure = storage_pressure(policy, None)
        return StorageStatus(pressure, policy, revision, None, None, None, None, None, unknown)
    missing = tuple(row.unknown_probes)
    return StorageStatus(
        pressure_for_stage(
            StorageStage(row.stage),
            free_space_known="free_space" not in missing and row.free_bytes is not None,
        ),
        policy,
        revision,
        row.checked_at,
        row.changed_at,
        row.database_bytes,
        row.wal_bytes,
        row.free_bytes,
        missing,
    )


@dataclass(frozen=True)
class StorageGrowth:
    bytes_per_day: float | None
    days_remaining: float | None


def read_growth(session: Session, today: date) -> StorageGrowth:
    """Estimate from complete daily samples in the recent measurement window."""
    policy, _ = read_policy(session)
    samples = session.execute(
        select(StorageSampleRow.day, StorageSampleRow.stored_bytes)
        .where(
            StorageSampleRow.day <= today,
            StorageSampleRow.day >= today - timedelta(days=GROWTH_DAYS - 1),
        )
        .order_by(StorageSampleRow.day.desc())
        .limit(GROWTH_DAYS)
    ).all()
    if len(samples) < 2:
        return StorageGrowth(None, None)
    (last_day, last), (first_day, first) = samples[0], samples[-1]
    growth, elapsed = last - first, (last_day - first_day).days
    if growth <= 0 or elapsed <= 0:
        return StorageGrowth(None, None)
    return StorageGrowth(growth / elapsed, max(0.0, (policy.limit_bytes - last) * elapsed / growth))


def projected_days_remaining(session: Session, today: date) -> int | None:
    """Return whole days for callers of the original maintenance helper."""
    days = read_growth(session, today).days_remaining
    return int(days) if days is not None else None


def record_storage_loss(
    session: Session,
    source_id: str,
    since: datetime,
    until: datetime,
    count: int,
    *,
    generation: int | None = None,
) -> DirtyMarks:
    """Add observations refused under storage pressure to one hourly loss interval.

    Each hour has one row per source generation when it is available. The row
    runs from the first refusal to the last one. The caller counts each refusal once.
    """
    if count < 1:
        raise ValueError("a storage loss must count at least one observation")
    if until <= since:
        raise ValueError("a storage loss must cover a positive interval")
    marks = mark_interval_dirty(session, since, until, source_id=source_id)
    hour = bucket_start(Grain.HOURLY, since)
    scope = (source_id, str(generation)) if generation is not None else (source_id,)
    id = ingestion_identity("storage-loss", *scope, hour.isoformat())
    statement = insert(SourceCoverageRow).values(
        id=id,
        source_id=source_id,
        kind="loss",
        since=since,
        until=until,
        state="gap",
        note="Observation loss: storage_limit",
        dropped_count=count,
    )
    session.execute(
        statement.on_conflict_do_update(
            index_elements=[SourceCoverageRow.id],
            set_={
                "since": func.least(SourceCoverageRow.since, statement.excluded.since),
                "until": func.greatest(SourceCoverageRow.until, statement.excluded.until),
                "dropped_count": SourceCoverageRow.dropped_count + statement.excluded.dropped_count,
            },
        )
    )
    return marks
