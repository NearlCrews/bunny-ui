"""Actual PostgreSQL transaction, fencing, snapshot, and recovery acceptance."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event as ThreadEvent

import pytest
from bunnyui.domain.observations import Cursor, IdempotencyConflict, NodeNotFound, utc_now
from bunnyui.services.observations import ObservationService
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import WorkQuarantineRow
from bunnyui.storage.models import RuntimeState, UIEvent
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector, ProjectorLostLock
from bunnyui_fixture import FixtureAdapter, fixture_batch
from sqlalchemy import delete, func, select, text
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.integration


def seed(database: Database) -> tuple[ObservationService, PostgresObservationRepository]:
    repository = PostgresObservationRepository(database)
    fixture = FixtureAdapter()
    fixture.start(repository)
    fixture.collect()
    fixture.stop()
    with Projector(database) as projector:
        assert projector.run_once() == 1
    return ObservationService(repository), repository


def test_migration_empty_start_and_committed_work_only(database: Database) -> None:
    assert database.schema_ready()
    service = ObservationService(PostgresObservationRepository(database))
    before = service.snapshot()
    assert before.nodes == () and before.transmissions_paused
    service, repository = seed(database)
    snapshot = service.snapshot()
    assert len(snapshot.nodes) == 3 and len(snapshot.links) == 1
    result = service.enqueue_watch("fixture-ridge", True, "watch-1")
    assert not result.duplicate
    assert not next(node.watched for node in service.snapshot().nodes if node.id == "fixture-ridge")
    assert service.enqueue_watch("fixture-ridge", True, "watch-1").duplicate
    with pytest.raises(IdempotencyConflict):
        service.enqueue_watch("fixture-ridge", False, "watch-1")
    with pytest.raises(NodeNotFound):
        service.enqueue_watch("missing", True, "watch-missing")
    with Projector(database) as projector:
        assert projector.run_once() == 1
        assert projector.run_once() == 0
    after = service.snapshot()
    assert next(node.watched for node in after.nodes if node.id == "fixture-ridge")
    batch = repository.read_events(snapshot.cursor, frozenset({"observe:read"}))
    assert len(batch.events) == 1 and batch.events[0].kind == "node.watched"
    assert batch.cursor == after.cursor


def test_a_changed_fixture_replaces_its_link(database: Database) -> None:
    service, repository = seed(database)
    batch = fixture_batch()
    changed = replace(batch, links=(replace(batch.links[0], snr_db=-3.5),))
    repository.submit_fixture(changed, "changed-fixture")
    with Projector(database) as projector:
        assert projector.run_once() == 1
    assert [link.snr_db for link in service.snapshot().links] == [-3.5]


def test_concurrent_duplicate_submission_and_gapless_commits(database: Database) -> None:
    service, _ = seed(database)

    def enqueue(_index: int):
        return service.enqueue_watch("fixture-ridge", True, "concurrent")

    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(pool.map(enqueue, range(8)))
    assert len({receipt.work_id for receipt in receipts}) == 1
    assert sum(not receipt.duplicate for receipt in receipts) == 1
    with Projector(database) as projector:
        assert projector.run_once() == 1
    cursor = Cursor.parse(service.snapshot().cursor)
    with database.session() as session:
        assert tuple(session.scalars(select(UIEvent.sequence).order_by(UIEvent.sequence))) == tuple(
            range(1, cursor.sequence + 1)
        )


def test_projection_failure_rolls_back_sequence_and_all_batch_changes(database: Database) -> None:
    service, repository = seed(database)
    before = service.snapshot()
    repository.append_watch("fixture-ridge", True, "applied-before-failure")
    repository.append_watch("fixture-repeater", True, "fails-temporarily")
    # The server itself rejects the second item, as it does for a serialization conflict.
    with database.session() as session:
        session.execute(
            text("""CREATE FUNCTION fixture_conflict() RETURNS trigger LANGUAGE plpgsql AS $$
                BEGIN
                    IF NEW.id = 'fixture-repeater' THEN
                        RAISE EXCEPTION 'fixture' USING ERRCODE = '40001';
                    END IF;
                    RETURN NEW;
                END $$""")
        )
        session.execute(
            text("""CREATE TRIGGER fixture_conflict BEFORE UPDATE ON node_projection
                FOR EACH ROW EXECUTE FUNCTION fixture_conflict()""")
        )
    with Projector(database) as projector, pytest.raises(ProjectorLostLock):
        projector.run_once()
    failed = service.snapshot()
    assert failed.cursor == before.cursor and failed.pending_work == 2
    watched = {node.id for node in failed.nodes if node.watched}
    assert not watched & {"fixture-ridge", "fixture-repeater"}
    with database.session() as session:
        assert session.scalar(select(func.count()).select_from(WorkQuarantineRow)) == 0
        session.execute(text("DROP TRIGGER fixture_conflict ON node_projection"))
    with Projector(database) as projector:
        assert projector.run_once() == 2
    assert (
        Cursor.parse(service.snapshot().cursor).sequence == Cursor.parse(before.cursor).sequence + 2
    )


def test_only_one_projector_and_loss_of_lock_connection_is_fatal(database: Database) -> None:
    first, second = Projector(database), Projector(database)
    assert first.acquire()
    assert not second.acquire()
    with database.session() as session:
        pid = session.execute(
            text(
                "SELECT pid FROM pg_locks WHERE locktype='advisory' AND granted "
                "AND pid <> pg_backend_pid() AND classid = (:lock >> 32) "
                "AND objid = (:lock & 4294967295)"
            ),
            {"lock": 478033288742},
        ).scalar_one()
        session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
    with pytest.raises(ProjectorLostLock):
        first.run_once()
    with pytest.raises(ProjectorLostLock):
        first.acquire()
    assert second.acquire()
    second.release()


def test_repeatable_read_snapshot_cannot_mix_cursor_with_new_projections(
    database: Database,
    app_engine: Engine,
) -> None:
    from threading import get_ident

    from sqlalchemy import event

    service, repository = seed(database)
    before = service.snapshot()
    ready, completed = ThreadEvent(), ThreadEvent()
    reader_thread: list[int] = []

    def pause_after_cursor_query(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if reader_thread and get_ident() == reader_thread[0] and "FROM runtime_state" in statement:
            ready.set()
            assert completed.wait(timeout=5)

    def snapshot_reader():
        reader_thread.append(get_ident())
        return service.snapshot()

    event.listen(app_engine, "after_cursor_execute", pause_after_cursor_query)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(snapshot_reader)
            assert ready.wait(timeout=5)
            repository.append_watch("fixture-ridge", True, "between-snapshot-queries")
            with Projector(database) as projector:
                projector.run_once()
            completed.set()
            captured = pending.result(timeout=30)
    finally:
        completed.set()
        event.remove(app_engine, "after_cursor_execute", pause_after_cursor_query)
    assert captured.cursor == before.cursor
    assert not next(node.watched for node in captured.nodes if node.id == "fixture-ridge")
    assert next(node.watched for node in service.snapshot().nodes if node.id == "fixture-ridge")


def test_event_resume_permissions_expiry_and_restore_epoch(database: Database) -> None:
    service, repository = seed(database)
    before = service.snapshot()
    # A privileged-only event is a delivery fixture, inserted within one
    # test-only transaction, never an application submission path.
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.sequence += 1
        session.add(
            UIEvent(
                epoch=state.epoch,
                sequence=state.sequence,
                kind="message.fixture",
                permission_scope="messages:read",
                occurred_at=utc_now(),
                payload={"fixture": True},
            )
        )
    filtered = repository.read_events(before.cursor, frozenset({"observe:read"}))
    assert filtered.events == ()
    assert filtered.cursor == service.snapshot().cursor
    permitted = repository.read_events(before.cursor, frozenset({"messages:read"}))
    assert permitted.events[0].kind == "message.fixture"
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None
        state.retained_from = state.sequence + 1
        # A new state is already paused, so only a resumed one shows that the reset pauses it.
        state.transmissions_paused = False
        session.execute(delete(UIEvent))
    assert (
        repository.read_events(before.cursor, frozenset({"observe:read"})).reason
        == "cursor_expired"
    )
    assert not service.snapshot().transmissions_paused
    with Projector(database) as projector:
        projector.reset_epoch()
    restored = service.snapshot()
    assert restored.transmissions_paused and restored.nodes == before.nodes
    assert Cursor.parse(restored.cursor).sequence == 0
    assert (
        repository.read_events(filtered.cursor, frozenset({"observe:read"})).reason
        == "epoch_changed"
    )


def test_schema_mismatch_is_not_ready_and_blocks_claiming_work(database: Database) -> None:
    with database.session() as session:
        session.execute(text("UPDATE alembic_version SET version_num='future'"))
    assert not database.schema_ready()
    with Projector(database) as projector, pytest.raises(RuntimeError, match="schema"):
        projector.run_once()


def test_failed_lock_acquisition_discards_the_physical_session(
    database: Database, worker_engine: Engine
) -> None:
    from sqlalchemy import event
    from sqlalchemy.exc import SQLAlchemyError

    def fail_after_lock(
        _connection: object,
        _cursor: object,
        statement: str,
        _parameters: object,
        _context: object,
        _executemany: bool,
    ) -> None:
        if statement == "SELECT pg_backend_pid()":
            raise SQLAlchemyError("injected fixture failure after advisory lock")

    event.listen(worker_engine, "before_cursor_execute", fail_after_lock)
    try:
        with pytest.raises(ProjectorLostLock, match="acquisition"):
            Projector(database).acquire()
    finally:
        event.remove(worker_engine, "before_cursor_execute", fail_after_lock)
    with Projector(database):
        pass
    with database.session() as session:
        held = session.execute(
            text(
                "SELECT count(*) FROM pg_locks WHERE locktype='advisory' AND granted "
                "AND classid = (:lock >> 32) AND objid = (:lock & 4294967295)"
            ),
            {"lock": 478033288742},
        ).scalar_one()
    assert held == 0


def test_projector_checks_schema_on_owner_when_new_connections_are_unavailable(
    database: Database, worker_engine: Engine
) -> None:
    from sqlalchemy import event
    from sqlalchemy.exc import SQLAlchemyError

    def reject_new_checkout(*_args: object) -> None:
        raise SQLAlchemyError("fictional new-connection outage")

    with Projector(database) as projector:
        event.listen(worker_engine, "checkout", reject_new_checkout)
        try:
            # The existing owner is healthy. A separate readiness connection
            # would hide this failure as a schema mismatch and end the worker.
            assert projector.run_once() == 0
        finally:
            event.remove(worker_engine, "checkout", reject_new_checkout)
