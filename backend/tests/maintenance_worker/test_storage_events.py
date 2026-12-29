"""Each change of storage stage or policy is announced once, even when the worker stops."""

from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.api.schemas import EventEnvelope
from bunnyui.domain.observations import Cursor, utc_now
from bunnyui.domain.retention import StoragePolicy
from bunnyui.runtime import maintenance as scheduler
from bunnyui.runtime.storage_maintenance import StorageMaintenance
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import StorageProbe, record_probe, save_policy
from bunnyui.storage.models import CommittedWork, UIEvent
from bunnyui.storage.projector import (
    STORAGE_HEALTH,
    STORAGE_POLICY_CHANGED,
    Projector,
    ProjectorLostLock,
    queue_storage_transitions,
)
from bunnyui.storage.retention_tables import StorageTransitionRow
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import func, select, text

from backend.tests.data.test_poison_work import CANARY, add_work, quarantined
from backend.tests.maintenance_worker.support import (
    drain,
    end_projector_session,
    events_after,
    scheduled,
    start_cursor,
    usage,
)
from backend.tests.retention.test_maintenance import Host

pytestmark = pytest.mark.integration


def announced(database: Database, cursor: str) -> list[tuple[str, str]]:
    events = events_after(database, cursor)
    assert {event.kind for event in events} <= {STORAGE_HEALTH}
    payloads = [event.payload for event in events]
    return [(str(item["previous_stage"]), str(item["stage"])) for item in payloads]


def transition(database: Database, *stored_gibibytes: int) -> None:
    """Record changes of stage without announcing them, as a worker does before it stops."""
    for stored in stored_gibibytes:
        with database.session() as session:
            assert record_probe(session, usage(utc_now(), stored)) is not None


def test_scheduled_measurements_announce_only_changes_of_stage(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    before, host = start_cursor(database), Host(utc_now())
    stored = [1]

    def probe(_session: object, _path: object, now: datetime) -> StorageProbe:
        return usage(now, stored[0])

    monkeypatch.setattr(scheduler, "probe_storage", probe)
    maintenance = scheduled(database, host)
    with Projector(database) as projector:
        # 1, 18, 19, and 20 GiB are in different stages. Repeats and small changes are not.
        for amount in (1, 1, 2, 18, 18, 19, 20, 1):
            stored[0] = amount
            drain(maintenance, projector)
            projector.run_once()
            host.wait(61)
        assert announced(database, before) == [
            ("unknown", "normal"),
            ("normal", "raw_limited"),
            ("raw_limited", "detail_limited"),
            ("detail_limited", "stopped"),
            ("stopped", "normal"),
        ]
        assert projector.run_once() == 0
    events = events_after(database, before)
    start = Cursor.parse(before)
    assert [event.cursor for event in events] == [
        str(Cursor(start.epoch, start.sequence + offset)) for offset in range(1, len(events) + 1)
    ]
    assert events[-1].cursor == start_cursor(database)
    for event in events:
        assert set(event.payload) == {"stage", "previous_stage", "policy_revision"}
        EventEnvelope.model_validate(
            {
                "id": event.cursor,
                "type": event.kind,
                "occurred_at": event.occurred_at,
                "data": event.payload,
            }
        )


def test_a_change_recorded_before_a_crash_is_announced_once_and_in_order(
    database: Database,
) -> None:
    before, host = start_cursor(database), Host(utc_now())
    transition(database, 1, 18)
    assert announced(database, before) == []
    maintenance = scheduled(database, host)
    with Projector(database) as projector:
        # Queuing the same changes again adds nothing.
        with projector.transaction() as session:
            assert queue_storage_transitions(session) == 2
            assert queue_storage_transitions(session) == 0
        maintenance.run(projector, busy=False)
        end_projector_session(database)
        with pytest.raises(ProjectorLostLock):
            projector.run_once()
    for _ in range(2):
        # Neither a new projector nor a new worker repeats a finished announcement.
        with Projector(database) as projector:
            StorageMaintenance(database.engine).run(projector, busy=False)
            maintenance.run(projector, busy=False)
            projector.run_once()
    assert announced(database, before)[:2] == [("unknown", "normal"), ("normal", "raw_limited")]
    with database.session() as session:
        recorded = session.scalar(select(func.count()).select_from(StorageTransitionRow))
        queued = session.scalars(
            select(CommittedWork).where(CommittedWork.kind == STORAGE_HEALTH)
        ).all()
        assert len(queued) == recorded
        assert {work.idempotency_key for work in queued} == {
            f"{STORAGE_HEALTH}:{work.payload['transition_id']}" for work in queued
        }


def test_a_rolled_back_event_is_stored_once_after_the_retry(database: Database) -> None:
    before = start_cursor(database)
    transition(database, 1)
    with database.session() as session:
        assert queue_storage_transitions(session) == 1
        session.execute(
            text("""CREATE FUNCTION fixture_failure() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN RAISE EXCEPTION 'fixture' USING ERRCODE = '40001'; END $$""")
        )
        session.execute(
            text("""CREATE TRIGGER fixture_failure BEFORE INSERT ON ui_event
                FOR EACH ROW EXECUTE FUNCTION fixture_failure()""")
        )
    with Projector(database) as projector, pytest.raises(ProjectorLostLock):
        projector.run_once()
    assert start_cursor(database) == before
    with database.session() as session:
        session.execute(text("DROP TRIGGER fixture_failure ON ui_event"))
    with Projector(database) as projector:
        assert [projector.run_once() for _ in range(2)] == [1, 0]
    assert announced(database, before) == [("unknown", "normal")]


def test_a_policy_change_is_announced_with_its_revision_only(database: Database) -> None:
    before = start_cursor(database)
    with database.session() as session:
        revision = save_policy(session, StoragePolicy(limit_bytes=10**12), 1)
        queue_work(
            session, STORAGE_POLICY_CHANGED, {"revision": revision}, "fixture-policy:projection"
        )
    with Projector(database) as projector:
        assert [projector.run_once() for _ in range(2)] == [1, 0]
    (event,) = events_after(database, before)
    assert (event.kind, event.payload) == (STORAGE_POLICY_CHANGED, {"revision": 2})


def test_invalid_storage_work_is_set_aside_without_its_payload(database: Database) -> None:
    invalid: tuple[tuple[str, dict[str, Any], str], ...] = (
        (STORAGE_HEALTH, {}, "invalid_work_payload"),
        (STORAGE_HEALTH, {"transition_id": 7}, "invalid_work_payload"),
        (STORAGE_HEALTH, {"transition_id": CANARY}, "invalid_work_payload"),
        (STORAGE_HEALTH, {"transition_id": str(uuid4())}, "storage_transition_unavailable"),
        (STORAGE_POLICY_CHANGED, {"note": CANARY}, "invalid_work_payload"),
        *(
            (STORAGE_POLICY_CHANGED, {"revision": revision}, "invalid_storage_policy_work")
            # The stored policy has revision 1.
            for revision in (True, 0, 2, 1.0, CANARY, None)
        ),
        # Another name in the same family is not accepted.
        ("storage.unknown", {"stage": "normal"}, "unknown_work_kind"),
    )
    expected = {
        add_work(database, kind, payload, index): reason
        for index, (kind, payload, reason) in enumerate(invalid)
    }
    with Projector(database) as projector:
        assert projector.run_once() == len(invalid)
    assert {id: row.reason for id, row in quarantined(database).items()} == expected
    with database.session() as session:
        events = session.scalars(select(UIEvent)).all()
        assert {event.kind for event in events} == {"projection.health"}
        assert all(CANARY not in str(event.payload) for event in events)
