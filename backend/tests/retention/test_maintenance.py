"""The scheduler does one bounded unit at a time, and says why a task is waiting."""

from collections.abc import Generator
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from bunnyui.domain.rollups import BlockedReason
from bunnyui.runtime.maintenance import (
    CLOCK_SUSPENSION_SECONDS,
    DATABASE_BUSY,
    ClockGuard,
    Maintenance,
    MaintenanceRules,
)
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.partition_maintenance import partition_days
from bunnyui.storage.retention import activate_guarantees, read_floors
from bunnyui.storage.retention_tables import MaintenanceTaskRow
from sqlalchemy import text
from sqlalchemy.orm import Session

from backend.tests.retention.support import (
    DAY,
    EXPIRED,
    NEXT_DAY,
    apply_metadata,
    at,
    count,
    release_request,
    store,
    store_history,
    store_node,
)

RULES = MaintenanceRules(apply_metadata, release_request)


class Host:
    """A wall clock and an elapsed-time clock that normally agree."""

    def __init__(self, now: datetime) -> None:
        self.now, self.elapsed = now, 1000.0

    def wait(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)
        self.elapsed += seconds

    def clock(self) -> float:
        return self.elapsed


def prepare(database: Database, *, fence: bool) -> None:
    store(database)
    with database.session() as session:
        store_node(session)
        store_history(session, "expired", [at(10)])
        store_history(session, "kept", [at(30)])
        activate_guarantees(session, late_fence=fence, digest_retry=fence)


def drain(maintenance: Maintenance, host: Host) -> list[str]:
    """Run until no task has work, and return the tasks that progressed."""
    done: list[str] = []
    while (step := maintenance.run_step(host.now)).task is not None:
        done.append(step.task)
        assert len(done) < 500
    return done


def blocked(database: Database, name: str) -> str | None:
    with database.session() as session:
        row = session.get(MaintenanceTaskRow, name)
        assert row is not None
        assert (row.blocked_reason is None) == (row.blocked_since is None)
        return row.blocked_reason


def attached(database: Database) -> bool:
    with database.session() as session:
        return DAY.date() in partition_days(session)


@pytest.mark.integration
def test_scheduled_steps_retire_an_expired_day(database: Database, tmp_path: Path) -> None:
    prepare(database, fence=True)
    host = Host(EXPIRED)
    maintenance = Maintenance(
        database.session, database.engine, RULES, free_space_path=tmp_path, clock=host.clock
    )
    done: list[str] = []
    for _ in range(12):
        done += drain(maintenance, host)
        host.wait(301)
    assert {"seed", "recompute", "finalize", "metadata", "retire", "prune_receipts"} <= set(done)
    # Both stored days are complete, and each final bucket was a separate step.
    assert done.count("finalize") >= 50
    assert not attached(database) and count(database, ObservationHistoryRow) == 1
    with database.session() as session:
        assert read_floors(session).detail == NEXT_DAY
    assert blocked(database, "retire") is None


@pytest.mark.integration
def test_without_a_late_fence_nothing_is_removed(database: Database) -> None:
    prepare(database, fence=False)
    host = Host(EXPIRED)
    maintenance = Maintenance(database.session, database.engine, RULES, clock=host.clock)
    for _ in range(4):
        done = drain(maintenance, host)
        assert not any(name == "retire" or name.startswith("prune_") for name in done)
        host.wait(301)
    assert attached(database) and count(database, ObservationHistoryRow) == 2
    for name in ("retire", "metadata", "prune_cache_references", "prune_receipt_payloads"):
        assert blocked(database, name) == BlockedReason.LATE_FENCE_INACTIVE
    # Summaries do not need the fence.
    assert blocked(database, "finalize") is None


@pytest.mark.integration
def test_a_forward_clock_step_retires_nothing(database: Database) -> None:
    prepare(database, fence=True)
    host = Host(NEXT_DAY)
    maintenance = Maintenance(database.session, database.engine, RULES, clock=host.clock)
    drain(maintenance, host)
    with database.session() as session:
        before = read_floors(session)
    host.now = EXPIRED + timedelta(days=30)
    for _ in range(5):
        host.wait(301)
        assert set(drain(maintenance, host)) <= {"storage", "recompute"}
    assert attached(database)
    assert blocked(database, "retire") == BlockedReason.CLOCK_DISAGREEMENT
    with database.session() as session:
        assert read_floors(session) == before


@pytest.mark.integration
def test_a_lock_delays_one_task_without_stopping_the_others(database: Database) -> None:
    prepare(database, fence=True)
    host = Host(EXPIRED)

    @contextmanager
    def impatient() -> Generator[Session]:
        with database.session() as session:
            session.execute(text("SET LOCAL lock_timeout = '100ms'"))
            yield session

    maintenance = Maintenance(impatient, database.engine, RULES, clock=host.clock)
    drain(maintenance, host)
    host.wait(301)
    with database.session() as other:
        other.execute(text("LOCK TABLE source_request IN ACCESS EXCLUSIVE MODE"))
        # The day still retires while another task waits for its lock.
        assert "retire" in drain(maintenance, host)
    assert blocked(database, "prune_source_requests") == DATABASE_BUSY
    host.wait(301)
    drain(maintenance, host)
    assert blocked(database, "prune_source_requests") is None


def test_the_clock_guard_accepts_waiting_but_not_a_step() -> None:
    host = Host(DAY)
    guard = ClockGuard(host.clock)
    assert guard.trusts(host.now)
    host.wait(100_000)
    assert guard.trusts(host.now)
    for step in (timedelta(hours=1), timedelta(hours=-1)):
        host.now += step
        assert not guard.trusts(host.now)
        host.wait(CLOCK_SUSPENSION_SECONDS - 1)
        assert not guard.trusts(host.now)
        host.wait(1)
        assert guard.trusts(host.now)
