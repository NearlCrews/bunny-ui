"""Partitions exist before work needs them, and creating one never blocks a reader."""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from itertools import count
from threading import Event
from time import monotonic
from typing import Any

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.runtime import roles
from bunnyui.runtime.roles import PartitionSchedule, run_worker
from bunnyui.storage.database import Database, sqlstate
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    ObservationHistoryRow,
    WorkQuarantineRow,
)
from bunnyui.storage.models import CommittedWork, UIEvent
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.partition_maintenance import (
    DAYS_AHEAD,
    LOCK_ATTEMPTS,
    LOCK_TIMEOUT_MILLISECONDS,
    PartitionHeadroom,
    ensure_ingestion_partitions,
    partition_days,
    partition_headroom,
)
from bunnyui.storage.projector import Projector
from bunnyui.storage.source_tables import SourceCoverageRow, SourceHealthRow
from sqlalchemy import event, func, select, text
from sqlalchemy.engine import Connection, Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from backend.tests.data.test_poison_work import add_work
from backend.tests.mqtt.test_ingestion import NOW, delivery, observation, seed

pytestmark = pytest.mark.integration
EVERY_ATTEMPT_SECONDS = LOCK_ATTEMPTS * LOCK_TIMEOUT_MILLISECONDS / 1000


def name(day: date) -> str:
    return f"observation_history_{day:%Y%m%d}"


def drop(database: Database, *days: date) -> None:
    with database.session() as session:
        for day in days:
            session.execute(text(f"DROP TABLE {name(day)}"))


def existing(database: Database) -> frozenset[date]:
    with database.session() as session:
        return partition_days(session)


def rows(session: Session) -> int:
    return session.scalar(select(func.count()).select_from(ObservationHistoryRow)) or 0


def limit_waits(session: Session) -> None:
    session.execute(text("SET LOCAL lock_timeout = '300ms'"))


def test_creation_and_a_long_read_never_wait_for_each_other(database: Database) -> None:
    today = utc_now().date()
    last, old = today + timedelta(days=DAYS_AHEAD), today - timedelta(days=40)
    drop(database, last)
    with Projector(database) as projector, database.session("REPEATABLE READ") as reader:
        assert rows(reader) == 0
        # This read really does conflict with the statement that creation used before.
        with pytest.raises(OperationalError) as blocked, database.session() as session:
            limit_waits(session)
            session.execute(
                text(
                    f"CREATE TABLE {name(last)} PARTITION OF observation_history FOR VALUES "
                    f"FROM ('{last} 00:00:00+00') TO ('{last + timedelta(days=1)} 00:00:00+00')"
                )
            )
        assert sqlstate(blocked.value) == "55P03"
        started = monotonic()
        assert projector.maintain_partitions() == PartitionHeadroom(DAYS_AHEAD)
        assert monotonic() - started < EVERY_ATTEMPT_SECONDS
        assert rows(reader) == 0
    with database.session() as creator:
        ensure_ingestion_partitions(creator, (old,))
        # Creation has not committed, so it still holds every lock that it took.
        with database.session() as reader:
            limit_waits(reader)
            assert rows(reader) == 0
        with database.session() as writer:
            limit_waits(writer)
            writer.execute(
                text("""INSERT INTO observation_history
                    (received_at, receipt_id, network_id, source_id, packet_id, logical_id,
                     counts_as_traffic, possible_replay, notes, payload)
                    VALUES (now(), 'writer', 'fictional', 'fictional', 0, 'writer', false, false,
                        CAST('[]' AS jsonb), CAST('{}' AS jsonb))""")
            )
    assert {last, old} <= existing(database)


def test_attached_partition_has_the_indexes_and_constraints_of_the_others(
    database: Database,
) -> None:
    old = utc_now().date() - timedelta(days=40)
    with database.session() as session:
        ensure_ingestion_partitions(session, (old,))
        session.execute(
            text(
                f"CREATE TABLE {name(old - timedelta(days=1))} PARTITION OF observation_history "
                f"FOR VALUES FROM ('{old - timedelta(days=1)} 00:00:00+00') "
                f"TO ('{old} 00:00:00+00')"
            )
        )

        def shape(day: date) -> tuple[list[str], list[str]]:
            table = {"table": name(day)}
            indexes = session.scalars(
                text(
                    "SELECT indexdef FROM pg_indexes WHERE tablename = :table "
                    "AND schemaname = current_schema()"
                ),
                table,
            )
            constraints = session.scalars(
                text(
                    "SELECT contype::text || pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conrelid = to_regclass(:table)"
                ),
                table,
            )
            return (
                sorted(str(value).replace(name(day), "day") for value in indexes),
                sorted(str(value) for value in constraints),
            )

        assert shape(old) == shape(old - timedelta(days=1))
        assert len(shape(old)[0]) == 5


def test_two_creators_of_one_day_both_succeed(database: Database) -> None:
    old = utc_now().date() - timedelta(days=40)

    def create() -> None:
        with database.session() as session:
            ensure_ingestion_partitions(session, (old,))

    with ThreadPoolExecutor(max_workers=1) as pool:
        with database.session() as first:
            ensure_ingestion_partitions(first, (old,))
            second = pool.submit(create)
            assert not second.done()
        second.result(timeout=10)
    assert old in existing(database)


def test_lock_timeout_reports_degraded_headroom_and_a_retry_recovers(database: Database) -> None:
    today = utc_now().date()
    drop(database, *(today + timedelta(days=offset) for offset in range(2, DAYS_AHEAD + 1)))
    with Projector(database) as projector:
        with database.session() as blocker:
            blocker.execute(text("LOCK TABLE observation_history IN SHARE UPDATE EXCLUSIVE MODE"))
            started = monotonic()
            headroom = projector.maintain_partitions()
            assert monotonic() - started < EVERY_ATTEMPT_SECONDS + 2
            assert headroom == PartitionHeadroom(1)
            assert headroom.degraded and not headroom.complete
            # The waiting creator gave up, and the same projector still works.
            assert projector.run_once() == 0
        recovered = projector.maintain_partitions()
        assert recovered.complete and not recovered.degraded


def test_headroom_counts_only_consecutive_days(database: Database) -> None:
    today = utc_now().date()
    with database.session() as session:
        assert partition_headroom(session, today) == PartitionHeadroom(DAYS_AHEAD)
        assert partition_headroom(session, today + timedelta(days=DAYS_AHEAD)).degraded
    drop(database, today + timedelta(days=3))
    with database.session() as session:
        headroom = partition_headroom(session, today)
        assert headroom == PartitionHeadroom(2) and not headroom.degraded
        assert not headroom.complete
    drop(database, today)
    with database.session() as session:
        assert partition_headroom(session, today) == PartitionHeadroom(0)


def pending(database: Database) -> int:
    return PostgresObservationRepository(database).read_snapshot().pending_work


def test_old_delayed_days_are_created_in_bounded_steps_without_losing_a_record(
    database: Database,
) -> None:
    repository = seed(database)
    old = [NOW - timedelta(days=30 + index) for index in range(10)]
    for index, at in enumerate(old):
        repository.append(delivery(f"old-{index}", observation(at), delayed=True))
    repository.append(delivery("live", replace(observation(utc_now()), packet_id=43)))
    assert not {at.date() for at in old} & existing(database)
    with Projector(database) as projector:
        # Eight days fit in one step. The two oldest records wait for the next one.
        assert projector.run_once() == 9
        assert pending(database) == 2
        assert projector.run_once() == 2
        assert projector.run_once() == 0
    with database.session() as session:
        stored = set(session.scalars(select(ObservationHistoryRow.received_at)))
        assert len(stored) == 11 and set(old) < stored
        assert session.scalar(select(func.count()).select_from(WorkQuarantineRow)) == 0


def test_blocked_old_day_stays_pending_without_holding_back_current_work(
    database: Database,
) -> None:
    repository = seed(database)
    old = NOW - timedelta(days=30)
    repository.append(delivery("old", observation(old), delayed=True))
    repository.append(delivery("live", replace(observation(utc_now()), packet_id=43)))
    with Projector(database) as projector:
        with database.session() as blocker:
            blocker.execute(text("LOCK TABLE observation_history IN SHARE UPDATE EXCLUSIVE MODE"))
            # Even a batch of one skips the record that has nowhere to go.
            assert projector.run_once(limit=1) == 1
            assert pending(database) == 1 and old.date() not in existing(database)
        assert projector.run_once(limit=1) == 1
    assert pending(database) == 0
    with database.session() as session:
        assert rows(session) == 2


def waiting(database: Database) -> set[str]:
    with database.session() as session:
        ids = session.scalars(select(CommittedWork.id).where(CommittedWork.processed_at.is_(None)))
        return {str(id) for id in ids}


def assert_no_recorded_loss(database: Database) -> None:
    with database.session() as session:
        for table in (WorkQuarantineRow, SourceCoverageRow, SourceHealthRow):
            assert session.scalar(select(func.count()).select_from(table)) == 0
        dropped = select(IngestionReceiptRow.id).where(IngestionReceiptRow.drop_reason.is_not(None))
        assert list(session.scalars(dropped)) == []


@pytest.mark.parametrize("limit", [1, 2, 100])
def test_current_work_passes_every_blocked_day_and_each_day_recovers(
    database: Database, limit: int
) -> None:
    repository = seed(database)
    packet_ids = count(1)

    def enqueue(at: datetime, amount: int) -> set[str]:
        items = [replace(observation(at), packet_id=next(packet_ids)) for _ in range(amount)]
        return {
            repository.append(delivery(f"packet-{item.packet_id}", item, delayed=True)).work_id
            for item in items
        }

    # Each old day fills a whole batch, so current work is behind two full batches.
    first, second = NOW - timedelta(days=31), NOW - timedelta(days=30)
    old = enqueue(first, limit) | enqueue(second, limit)
    enqueue(utc_now(), 2)
    old_days = {first.date(), second.date()}
    assert not old_days & existing(database)
    with Projector(database) as projector:
        with database.session() as blocker:
            blocker.execute(text("LOCK TABLE observation_history IN SHARE UPDATE EXCLUSIVE MODE"))
            finished = [projector.run_once(limit=limit) for _ in range(3)]
            assert finished == ([1, 1, 0] if limit == 1 else [2, 0, 0])
            assert waiting(database) == old and not old_days & existing(database)
            assert_no_recorded_loss(database)
        # The same projector stores each old day once creation can take its lock.
        assert [projector.run_once(limit=limit) for _ in range(3)] == [limit, limit, 0]
    assert waiting(database) == set() and old_days <= existing(database)
    assert_no_recorded_loss(database)
    with database.session() as session:
        stored = set(session.scalars(select(ObservationHistoryRow.receipt_id)))
        assert old < stored and len(stored) == len(old) + 2
        events = list(session.scalars(select(UIEvent).order_by(UIEvent.sequence)))
        assert [row.sequence for row in events] == list(range(1, len(events) + 1))
        # The stored packets are texts, which also change the messages.
        assert {row.kind for row in events} == {"source.observation", "messages.changed"}
        totals = [row.payload for row in events if row.kind == "source.observation"]
        assert sum(int(payload["observations"]) for payload in totals) == len(stored)
        assert sum(int(payload["dropped"]) for payload in totals) == 0


def test_blocked_days_hold_back_only_observations_that_need_them(database: Database) -> None:
    repository = seed(database)
    first, second = NOW - timedelta(days=31), NOW - timedelta(days=30)
    old = [
        repository.append(delivery(f"old-{at:%d}", observation(at), delayed=True)).work_id
        for at in (first, second)
    ]
    # A receipt named by work of another kind does not decide where that work is stored.
    fixture: dict[str, Any] = {"nodes": [], "sources": [], "links": [], "receipt_id": old[0]}
    add_work(database, "fixture.load", fixture)
    # Work for a receipt that is already projected stores nothing, so it needs no day.
    duplicate = observation(first - timedelta(hours=1))
    projected = repository.append(delivery("projected", duplicate, delayed=True)).work_id
    with database.session() as session:
        receipt = session.get(IngestionReceiptRow, projected)
        assert receipt is not None
        receipt.projected_at = utc_now()
    last_day = observation(datetime(9999, 12, 31, 12, tzinfo=UTC))
    unsupported = repository.append(delivery("last-day", last_day)).work_id
    with Projector(database) as projector, database.session() as blocker:
        blocker.execute(text("LOCK TABLE observation_history IN SHARE UPDATE EXCLUSIVE MODE"))
        assert [projector.run_once(limit=1) for _ in range(4)] == [1, 1, 1, 0]
    assert waiting(database) == set(old)
    with database.session() as session:
        (item,) = session.scalars(select(WorkQuarantineRow))
        assert (str(item.work_id), item.reason) == (unsupported, "unsupported_receive_time")


def test_missing_day_that_arrives_after_preparation_does_not_hold_back_current_work(
    database: Database,
) -> None:
    repository = seed(database)
    late = delivery("late", observation(NOW - timedelta(days=30)), delayed=True)
    live = delivery("live", replace(observation(utc_now()), packet_id=43))

    class InterruptedProjector(Projector):
        def _prepare_days(self, connection: Connection, limit: int) -> bool:
            days_missing = super()._prepare_days(connection, limit)
            # A later call repeats both receipts, which adds no work.
            repository.append(late)
            repository.append(live)
            return days_missing

    with InterruptedProjector(database) as projector:
        assert projector.run_once(limit=1) == 1
        assert waiting(database) == {repository.append(late).work_id}
        assert projector.run_once(limit=1) == 1
    assert waiting(database) == set()
    assert_no_recorded_loss(database)


def test_projection_transaction_contains_no_partition_statement(
    database: Database,
    worker_engine: Engine,
) -> None:
    repository = seed(database)
    repository.append(delivery("old", observation(NOW - timedelta(days=30)), delayed=True))
    transactions: list[list[str]] = [[]]

    def statement(*values: Any) -> None:
        transactions[-1].append(str(values[2]))

    def finished(_connection: object) -> None:
        transactions.append([])

    event.listen(worker_engine, "before_cursor_execute", statement)
    event.listen(worker_engine, "commit", finished)
    try:
        with Projector(database) as projector:
            assert projector.run_once() == 1
    finally:
        event.remove(worker_engine, "before_cursor_execute", statement)
        event.remove(worker_engine, "commit", finished)

    def containing(*prefixes: str) -> list[int]:
        return [
            index
            for index, statements in enumerate(transactions)
            if any(value.startswith(prefixes) for value in statements)
        ]

    created = containing("CREATE TABLE", "ALTER TABLE", "LOCK TABLE")
    projected = containing("INSERT INTO observation_history")
    assert len(created) == len(projected) == 1 and created[0] < projected[0]


def test_idle_worker_restores_missing_days(database: Database) -> None:
    today = utc_now().date()
    ahead = {today + timedelta(days=offset) for offset in range(1, DAYS_AHEAD + 1)}
    drop(database, *ahead)
    stop = Event()
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(run_worker, database, stop, poll_seconds=0.01)
        try:
            deadline = monotonic() + 5
            while not ahead <= existing(database) and monotonic() < deadline:
                stop.wait(0.01)
        finally:
            stop.set()
            worker.result(timeout=30)
    assert ahead <= existing(database)


def test_schedule_retries_soon_and_reports_only_changes(
    database: Database, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    results = [PartitionHeadroom(days) for days in (1, 0, 5, 7, 7)]
    calls: list[float] = []
    clock = [1000.0]

    class ScriptedProjector(Projector):
        def maintain_partitions(self) -> PartitionHeadroom:
            calls.append(clock[0])
            return results[len(calls) - 1]

    monkeypatch.setattr(roles, "monotonic", lambda: clock[0])
    schedule, projector = PartitionSchedule(), ScriptedProjector(database)
    for now in (1000.0, 1001.0, 1030.0, 1060.0, 1090.0, 1120.0, 4689.0, 4690.0):
        clock[0] = now
        schedule.run_if_due(projector)
    assert calls == [1000.0, 1030.0, 1060.0, 1090.0, 4690.0]
    assert [json.loads(line) for line in capsys.readouterr().err.splitlines()] == [
        {"event": "partition_headroom", "state": "degraded", "days": 1},
        {"event": "partition_headroom", "state": "recovered", "days": 5},
    ]
