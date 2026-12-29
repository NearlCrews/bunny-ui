"""The worker maintains storage when it is idle and when it is not, without delaying work."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic
from typing import cast

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.runtime import roles
from bunnyui.runtime.maintenance import DATABASE_BUSY
from bunnyui.runtime.roles import run_worker
from bunnyui.runtime.storage_maintenance import PROJECTION_SHARE, StorageMaintenance
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import EvidenceState
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.projector import MAINTENANCE_LOCK_MILLISECONDS, Projector, ProjectorLostLock
from bunnyui.storage.retention import read_floors
from bunnyui.storage.retention_tables import MaintenanceStateRow, MaintenanceTaskRow
from bunnyui.storage.rollup_tables import RollupBucketRow
from sqlalchemy import func, select, text, update
from sqlalchemy.engine import URL

from backend.tests.maintenance_worker.support import (
    admit,
    drain,
    drop_reasons,
    end_projector_session,
    scheduled,
    waiting,
)
from backend.tests.mqtt.test_ingestion import seed
from backend.tests.retention.support import count
from backend.tests.retention.test_maintenance import Host, blocked


def computed(database: Database) -> int:
    with database.session() as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(RollupBucketRow)
                .where(RollupBucketRow.computed_at.is_not(None))
            )
            or 0
        )


def guarantees(database: Database) -> tuple[bool, bool]:
    with database.session() as session:
        state = session.get(MaintenanceStateRow, 1)
        assert state is not None
        return state.late_fence_active, state.digest_retry_active


def wait_for(condition: Callable[[], bool]) -> None:
    deadline, pause = monotonic() + 20, Event()
    while not condition():
        assert monotonic() < deadline, "the worker did not reach the expected state"
        pause.wait(0.02)


@pytest.mark.integration
def test_idle_worker_maintains_storage_and_still_projects_new_work(database: Database) -> None:
    seed(database)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run_worker, database, stop, poll_seconds=0.01)
        try:
            wait_for(lambda: computed(database) > 0)
            receipts = [admit(database, utc_now(), packet_id) for packet_id in (1, 2, 3)]
            wait_for(lambda: not waiting(database))
        finally:
            stop.set()
            worker.result(timeout=15)
    assert drop_reasons(database, *receipts) == [None, None, None]
    assert count(database, ObservationHistoryRow) == 3
    assert guarantees(database) == (True, True)
    with database.session() as session:
        assert read_floors(session).late is not None
    # The worker returned the role with its connection.
    with Projector(database):
        pass


@pytest.mark.integration
def test_full_batches_leave_room_for_maintenance_and_are_not_followed_by_a_wait(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    seed(database)
    at = utc_now()
    for packet_id in range(1, 251):
        admit(database, at, packet_id)
    order: list[str] = []
    progressed: list[bool] = []
    project, stop = Projector.run_once, Event()

    class RecordedMaintenance(StorageMaintenance):
        def run(self, projector: Projector, *, busy: bool) -> bool:
            result = super().run(projector, busy=busy)
            order.append("busy" if busy else "idle")
            progressed.append(result)
            return result

    def record(projector: Projector, limit: int = 100) -> int:
        result = project(projector, limit)
        order.append(str(result))
        return result

    def first_wait(_seconds: float | None = None) -> bool:
        order.append("wait")
        stop.set()
        return True

    monkeypatch.setattr(roles, "StorageMaintenance", RecordedMaintenance)
    monkeypatch.setattr(Projector, "run_once", record)
    monkeypatch.setattr(stop, "wait", first_wait)
    run_worker(database, stop)
    assert order == ["100", "busy", "100", "busy", "50", "idle", "wait"]
    assert count(database, ObservationHistoryRow) == 250
    # The first step finished its work while two more batches were waiting.
    assert progressed[0] and count(database, MaintenanceTaskRow) > 0


class ScriptedProjector(Projector):
    """Replace each maintenance step by a duration and a result."""

    def __init__(self, database: Database, host: Host, *steps: tuple[float, bool]) -> None:
        super().__init__(database)
        self.host, self.steps, self.started = host, list(steps), list[float]()

    def maintain_once[T](self, step: Callable[[], T]) -> T:
        self.started.append(self.host.elapsed)
        seconds, progressed = self.steps.pop(0)
        self.host.wait(seconds)
        return cast(T, progressed)


def test_a_slow_step_yields_to_a_backlog_and_a_useless_one_always_yields() -> None:
    database, host = Database(URL.create("postgresql+psycopg", host="127.0.0.1")), Host(utc_now())
    try:
        maintenance = scheduled(database, host)
        projector = ScriptedProjector(
            database, host, (10, True), (10, True), (10, True), (10, False), (0, False)
        )
        share = 10 * PROJECTION_SHARE
        assert maintenance.run(projector, busy=True)
        assert not maintenance.run(projector, busy=True)
        host.wait(share - 1)
        assert not maintenance.run(projector, busy=True)
        host.wait(1)
        assert maintenance.run(projector, busy=True)
        # Without a backlog, a step that achieved something is followed at once.
        assert maintenance.run(projector, busy=False)
        assert not maintenance.run(projector, busy=False)
        # That one achieved nothing, so even an idle worker pauses before the next.
        assert not maintenance.run(projector, busy=False)
        assert len(projector.started) == 4
        host.wait(share)
        assert not maintenance.run(projector, busy=False)
        assert len(projector.started) == 5 and projector.steps == []
    finally:
        database.dispose()


@pytest.mark.integration
def test_nothing_is_guaranteed_or_maintained_before_evidence_is_complete(
    database: Database,
) -> None:
    host = Host(utc_now())
    maintenance = scheduled(database, host)
    with database.session() as session:
        session.execute(update(EvidenceState).values(ready=False))
    with Projector(database) as projector:
        assert not maintenance.run(projector, busy=False)
        assert guarantees(database) == (False, False)
        assert count(database, MaintenanceTaskRow) == 0
        with database.session() as session:
            assert read_floors(session).late is None
            session.execute(update(EvidenceState).values(ready=True))
        # The same worker continues as soon as the rebuild ends.
        drain(maintenance, projector)
    assert guarantees(database) == (True, True)
    with database.session() as session:
        assert read_floors(session).late is not None


@pytest.mark.integration
def test_a_temporary_lock_delays_one_task_but_neither_the_role_nor_projection(
    database: Database,
) -> None:
    seed(database)
    host = Host(utc_now())
    maintenance = scheduled(database, host)
    with Projector(database) as projector:
        with database.session() as other:
            # The very first step needs this row, before any task runs.
            other.execute(text("SELECT id FROM maintenance_state FOR UPDATE"))
            started = monotonic()
            assert not maintenance.run(projector, busy=False)
            assert monotonic() - started < MAINTENANCE_LOCK_MILLISECONDS / 1000 + 2
            assert guarantees(database) == (False, False)
            admit(database, utc_now(), 1)
            assert projector.run_once() == 1
        with database.session() as other:
            other.execute(text("LOCK TABLE source_request IN ACCESS EXCLUSIVE MODE"))
            assert drain(maintenance, projector) > 0
        assert blocked(database, "prune_source_requests") == DATABASE_BUSY
        host.wait(301)
        drain(maintenance, projector)
        assert blocked(database, "prune_source_requests") is None
        admit(database, utc_now(), 2)
        assert projector.run_once() == 1
    assert count(database, ObservationHistoryRow) == 2


@pytest.mark.integration
def test_maintenance_ends_with_its_projector_and_continues_with_the_next_one(
    database: Database,
) -> None:
    host = Host(utc_now())
    maintenance = scheduled(database, host)
    first = Projector(database)
    assert first.acquire()
    assert maintenance.run(first, busy=False)
    end_projector_session(database)
    with pytest.raises(ProjectorLostLock):
        maintenance.run(first, busy=False)
    before = computed(database)
    for _ in range(2):
        # The lost instance can never write again, even while nobody owns the role.
        with pytest.raises(ProjectorLostLock):
            maintenance.run(first, busy=False)
        with pytest.raises(ProjectorLostLock), first.transaction():
            raise AssertionError("a lost projector opened a transaction")
    assert computed(database) == before
    with Projector(database) as second:
        drain(maintenance, second)
        assert second.run_once() == 0
    assert computed(database) > before


@pytest.mark.integration
def test_a_schema_change_stops_maintenance_before_it_writes(database: Database) -> None:
    with Projector(database) as projector:
        with database.session() as session:
            session.execute(text("UPDATE alembic_version SET version_num = 'future'"))
        with pytest.raises(RuntimeError, match="schema"):
            StorageMaintenance(database.engine).run(projector, busy=False)
    assert guarantees(database) == (False, False)
    assert count(database, MaintenanceTaskRow) == 0
