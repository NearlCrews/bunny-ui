"""The snapshot and its events report set-aside work and prepared storage."""

from dataclasses import asdict, replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.api.schemas import EventEnvelope
from bunnyui.domain.observations import Cursor, Event, Snapshot, utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.partition_maintenance import DAYS_AHEAD
from bunnyui.storage.projector import Projector, ProjectorLostLock
from pydantic import TypeAdapter
from sqlalchemy import event, text
from sqlalchemy.engine import Engine

from backend.tests.data.test_partition_maintenance import drop
from backend.tests.data.test_poison_work import CANARY, add_work, run_once
from backend.tests.mqtt.test_ingestion import delivery, observation, read, seed

OBSERVE = frozenset({"observe:read"})
SET_ASIDE = ("projection.health", {"status": "quarantined", "count": 1})


def snapshot(database: Database) -> Snapshot:
    return PostgresObservationRepository(database).read_snapshot()


def events_after(database: Database, cursor: str) -> tuple[Event, ...]:
    batch = PostgresObservationRepository(database).read_events(cursor, OBSERVE)
    assert not batch.resync
    return batch.events


@pytest.mark.integration
def test_unknown_work_between_good_items_is_counted_and_announced_once(database: Database) -> None:
    repository = seed(database)
    before = snapshot(database)
    assert before.quarantined_work == 0
    repository.append(delivery("good", replace(observation(), packet_id=1)))
    add_work(database, "unknown", {"note": CANARY})
    repository.append(delivery("also-good", replace(observation(), packet_id=3)))
    assert run_once(database) == 3
    assert {packet.packet_id for packet in read(database).packets} == {1, 3}

    after = snapshot(database)
    assert (after.quarantined_work, after.pending_work) == (1, 0)
    assert CANARY not in str(asdict(after))
    events = events_after(database, before.cursor)
    assert [(row.kind, row.payload) for row in events] == [
        SET_ASIDE,
        ("source.observation", {"observations": 2, "dropped": 0}),
        ("messages.changed", {}),
    ]
    start = Cursor.parse(before.cursor)
    assert [row.cursor for row in events] == [
        str(Cursor(start.epoch, start.sequence + offset)) for offset in (1, 2, 3)
    ]
    # A client that applied both events is exactly at the snapshot that has the new count.
    assert events[-1].cursor == after.cursor
    for row in events:
        EventEnvelope.model_validate(
            {
                "id": row.cursor,
                "type": row.kind,
                "occurred_at": row.occurred_at,
                "data": row.payload,
            }
        )

    with Projector(database) as projector:
        assert projector.run_once() == 0
        repeated = snapshot(database)
        assert (repeated.cursor, repeated.quarantined_work) == (after.cursor, 1)
        # A restore deletes the events, but the work is still set aside.
        projector.reset_epoch()
    assert snapshot(database).quarantined_work == 1


@pytest.mark.integration
def test_rolled_back_batch_counts_its_bad_item_only_after_the_retry(database: Database) -> None:
    repository = seed(database)
    before = snapshot(database)
    add_work(database, "unknown", {})
    repository.append(delivery("good", observation()))
    with database.session() as session:
        session.execute(
            text("""CREATE FUNCTION fixture_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'fixture' USING ERRCODE = '40001'; END $$""")
        )
        session.execute(
            text("""CREATE TRIGGER fixture_failure BEFORE INSERT ON logical_packet
                FOR EACH ROW EXECUTE FUNCTION fixture_failure()""")
        )
    with pytest.raises(ProjectorLostLock):
        run_once(database)
    failed = snapshot(database)
    assert (failed.quarantined_work, failed.pending_work) == (0, 2)
    assert failed.cursor == before.cursor

    with database.session() as session:
        session.execute(text("DROP TRIGGER fixture_failure ON logical_packet"))
    assert run_once(database) == 2
    assert snapshot(database).quarantined_work == 1
    events = events_after(database, before.cursor)
    assert [row.kind for row in events] == [
        "projection.health",
        "source.observation",
        "messages.changed",
    ]


@pytest.mark.integration
def test_snapshot_never_combines_an_old_cursor_with_a_newer_count(
    database: Database, app_engine: Engine
) -> None:
    add_work(database, "unknown", {})
    before = snapshot(database)
    interruptions: list[str] = []

    def project_after_cursor_read(*values: Any) -> None:
        if not interruptions and "FROM runtime_state" in str(values[2]):
            interruptions.append("projected")
            assert run_once(database) == 1

    event.listen(app_engine, "after_cursor_execute", project_after_cursor_read)
    try:
        captured = snapshot(database)
    finally:
        event.remove(app_engine, "after_cursor_execute", project_after_cursor_read)
    assert interruptions == ["projected"]
    assert captured.cursor == before.cursor
    assert (captured.quarantined_work, captured.pending_work) == (0, 1)
    current = snapshot(database)
    assert (current.quarantined_work, current.pending_work) == (1, 0)
    assert current.cursor != before.cursor


@pytest.mark.integration
def test_snapshot_reports_missing_storage_days_until_maintenance_restores_them(
    database: Database,
) -> None:
    today = utc_now().date()
    assert snapshot(database).partition_days_ahead == DAYS_AHEAD == 7
    # Later days exist, but storage is not continuous past today.
    drop(database, today + timedelta(days=1))
    assert snapshot(database).partition_days_ahead == 0
    with Projector(database) as projector:
        assert projector.maintain_partitions().complete
    assert snapshot(database).partition_days_ahead == DAYS_AHEAD


def test_snapshots_without_the_new_fields_stay_valid() -> None:
    now = utc_now()
    positional = Snapshot("fixture:1", now, True, (), (), (), False, 2, now, 1.5)
    assert (positional.pending_work, positional.projection_lag_seconds) == (2, 1.5)
    stored = TypeAdapter(Snapshot).validate_python(
        {
            "cursor": "fixture:1",
            "occurred_at": now,
            "fixture": True,
            "nodes": [],
            "sources": [],
            "links": [],
        }
    )
    for value in (positional, stored):
        # An absent measurement stays unknown. It must not look like missing storage.
        assert (value.quarantined_work, value.partition_days_ahead) == (0, None)
