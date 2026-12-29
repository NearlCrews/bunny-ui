"""Fictional receipts, stages, and controlled clocks for worker maintenance tests."""

from dataclasses import replace
from datetime import datetime
from uuid import UUID, uuid4

from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.observations import Event, utc_now
from bunnyui.runtime.storage_maintenance import StorageMaintenance
from bunnyui.storage.database import Database
from bunnyui.storage.disk_usage import StorageProbe
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import PROJECTOR_LOCK, Projector
from sqlalchemy import select, text

from backend.tests.mqtt.test_ingestion import observation
from backend.tests.retention.test_maintenance import Host

SOURCE, NETWORK = "fictional-source", "fictional-network"
OBSERVE = frozenset({"observe:read"})
GIBIBYTE = 1024**3


def admit(database: Database, received_at: datetime, packet_id: int) -> str:
    """Store a receipt and its work as admission commits them, whatever the receive time.

    Admission can refuse an old record itself. These tests need one that it had accepted.
    """
    id = str(uuid4())
    with database.session() as session:
        session.add(
            IngestionReceiptRow(
                id=id,
                source_id=SOURCE,
                receipt_id=id,
                generation=7,
                origin_generation=7,
                network_id=NETWORK,
                received_at=received_at,
                ingest_class="delayed",
                payload=encode_observation(replace(observation(received_at), packet_id=packet_id)),
                projected_at=None,
                drop_reason=None,
            )
        )
        session.add(
            CommittedWork(
                id=UUID(id),
                idempotency_key=f"mqtt.observation:{id}",
                kind="mqtt.observation",
                payload={"receipt_id": id},
                created_at=utc_now(),
            )
        )
    return id


def drop_reasons(database: Database, *ids: str) -> list[str | None]:
    with database.session() as session:
        rows = [session.get(IngestionReceiptRow, id) for id in ids]
        assert all(row is not None and row.projected_at is not None for row in rows)
        return [row.drop_reason for row in rows if row is not None]


def waiting(database: Database) -> set[str]:
    with database.session() as session:
        ids = session.scalars(select(CommittedWork.id).where(CommittedWork.processed_at.is_(None)))
        return {str(id) for id in ids}


def usage(at: datetime, stored_gibibytes: int) -> StorageProbe:
    """Measure usage against the default limit of 20 GiB, with ample free space."""
    return StorageProbe(at, stored_gibibytes * GIBIBYTE, 0, 100 * GIBIBYTE)


def scheduled(database: Database, host: Host) -> StorageMaintenance:
    """Build the worker's scheduler with a controlled wall clock and elapsed-time clock."""
    return StorageMaintenance(database.engine, clock=host.clock, wall_clock=lambda: host.now)


def drain(maintenance: StorageMaintenance, projector: Projector) -> int:
    """Run until no task has work, and return the number of steps that progressed."""
    steps = 0
    while maintenance.run(projector, busy=False):
        steps += 1
        assert steps < 2000
    return steps


def start_cursor(database: Database) -> str:
    return PostgresObservationRepository(database).read_snapshot().cursor


def events_after(database: Database, cursor: str) -> tuple[Event, ...]:
    batch = PostgresObservationRepository(database).read_events(cursor, OBSERVE)
    assert not batch.resync
    return batch.events


def end_projector_session(database: Database) -> None:
    """Terminate the database session that owns the projector role."""
    with database.session() as session:
        pid = session.execute(
            text(
                "SELECT pid FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND classid = (:lock >> 32) AND objid = (:lock & 4294967295)"
            ),
            {"lock": PROJECTOR_LOCK},
        ).scalar_one()
        session.execute(text("SELECT pg_terminate_backend(:pid)"), {"pid": pid})
