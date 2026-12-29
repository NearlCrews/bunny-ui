"""A day of detail leaves PostgreSQL completely, safely, and without blocking a reader."""

from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from bunnyui.domain.ingestion import NodeClaim, TelemetryValue
from bunnyui.domain.packet_windows import STORED_BASIS
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import BlockedReason, MaintenanceBlocked, RollupFamily
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
)
from bunnyui.storage.metadata_baseline import (
    BaselinePosition,
    fold_metadata,
    restore_baseline,
)
from bunnyui.storage.models import Base, NodeProjection
from bunnyui.storage.partition_maintenance import partition_days
from bunnyui.storage.retention import (
    RETIREMENT_LOCK,
    PruneCategory,
    RetirementPhase,
    RetirementStep,
    activate_guarantees,
    partition_name,
    prune,
    read_floors,
    retire_next,
)
from bunnyui.storage.retention_tables import NodeMetadataBaselineRow, PartitionRetirementRow
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import ColumnElement, delete, exists, func, select, text, update

from backend.tests.mqtt.test_ingestion import apply, delivery, observation, seed
from backend.tests.retention.support import (
    DAY,
    EXPIRED,
    NEXT_DAY,
    NODE,
    SENDER,
    TODAY,
    apply_metadata,
    at,
    count,
    packet,
    reception,
    release_request,
    set_floors,
    settle,
    store,
    store_history,
    store_node,
    totals,
)

pytestmark = pytest.mark.integration


def retire(database: Database, now: datetime = EXPIRED, limit: int = 1000) -> RetirementStep | None:
    return retire_next(database.session, database.engine, now, limit=limit)


def refusal(database: Database) -> BlockedReason:
    with pytest.raises(MaintenanceBlocked) as blocked:
        retire(database)
    return blocked.value.reason


def fold(database: Database, until: datetime = NEXT_DAY, limit: int = 1000) -> int:
    with database.session() as session:
        return fold_metadata(session, until, apply_metadata, limit=limit)


def attached(database: Database) -> bool:
    with database.session() as session:
        return DAY.date() in partition_days(session)


def table_exists(database: Database) -> bool:
    with database.session() as session:
        return session.scalar(select(func.to_regclass(partition_name(DAY.date())))) is not None


def store_day(database: Database) -> None:
    """Store one packet inside the day, and one that continues after midnight."""
    store(database)
    with database.session() as session:
        store_node(session)
        store_history(session, "inside", [at(10), at(10.01)])
        store_history(session, "crossing", [at(23.99), at(24.01)])


def prepare(database: Database) -> None:
    store_day(database)
    set_floors(database)
    settle(database, EXPIRED)
    fold(database)


def test_each_missing_prerequisite_is_named_and_removes_nothing(database: Database) -> None:
    store_day(database)
    assert retire(database, EXPIRED - timedelta(microseconds=1)) is None
    assert refusal(database) is BlockedReason.LATE_FENCE_INACTIVE
    with database.session() as session:
        activate_guarantees(session, late_fence=True)
    assert refusal(database) is BlockedReason.NOT_SETTLED
    set_floors(database, settled_floor=NEXT_DAY)
    with database.session() as session:
        session.execute(
            update(IngestionReceiptRow)
            .where(IngestionReceiptRow.id == "inside-0")
            .values(projected_at=None)
        )
    assert refusal(database) is BlockedReason.PENDING_RECEIPTS
    with database.session() as session:
        session.execute(update(IngestionReceiptRow).values(projected_at=NEXT_DAY))
    assert refusal(database) is BlockedReason.LATER_PACKETS_ADMISSIBLE
    reach = NEXT_DAY + STORED_BASIS
    set_floors(database, late_floor=reach - timedelta(microseconds=1))
    assert refusal(database) is BlockedReason.LATER_PACKETS_ADMISSIBLE
    set_floors(database, late_floor=reach)
    assert refusal(database) is BlockedReason.ROLLUPS_NOT_FINAL
    # At this time only the first of the two days is old enough to be final.
    settle(database, NEXT_DAY + ROLLUP_FINAL_DELAY)
    assert refusal(database) is BlockedReason.NEXT_DAY_NOT_FINAL
    settle(database, NEXT_DAY + timedelta(days=1) + ROLLUP_FINAL_DELAY)
    assert refusal(database) is BlockedReason.METADATA_NOT_FOLDED
    fold(database)
    with database.session() as session:
        session.execute(
            text("""INSERT INTO cached_receipt
                (cache_key, received_at, order_id, receipt_id, value_digest, in_history)
                VALUES ('key', :at, gen_random_uuid(), 'inside-0', 'digest', false)"""),
            {"at": at(10)},
        )
    assert refusal(database) is BlockedReason.CACHE_REFERENCES_UNSETTLED
    assert attached(database) and count(database, PartitionRetirementRow) == 0
    assert count(database, ObservationHistoryRow) == 4
    with database.session() as session:
        assert read_floors(session).detail is None
        session.execute(delete(CachedReceiptRow))
    assert retire(database) == RetirementStep(DAY.date(), RetirementPhase.DETACHING)
    # Queries already exclude the day, although its partition is still attached.
    with database.session() as session:
        assert read_floors(session).detail == NEXT_DAY


def orphans(database: Database) -> dict[str, int]:
    """Count identities and evidence whose other half is missing."""
    history = ObservationHistoryRow
    with database.session() as session:

        def missing(model: type[Base], match: ColumnElement[bool]) -> int:
            unmatched = select(func.count()).select_from(model).where(~exists().where(match))
            return session.scalar(unmatched) or 0

        return {
            "packet": missing(LogicalPacketRow, history.logical_id == LogicalPacketRow.id),
            "history": missing(history, LogicalPacketRow.id == history.logical_id),
            "packet fact": missing(PacketFact, history.logical_id == PacketFact.id),
            "reception": missing(ReceptionFact, history.receipt_id == ReceptionFact.id),
            "telemetry": missing(TelemetryFact, PacketFact.id == TelemetryFact.packet),
            "link": missing(LinkFact, PacketFact.id == LinkFact.packet),
        }


@pytest.mark.parametrize("limit", [1, 1000])
def test_a_retired_day_leaves_no_orphan_and_keeps_its_summary(
    database: Database, limit: int
) -> None:
    prepare(database)
    before = {
        family: totals(database, family, TODAY)
        for family in (RollupFamily.RECEPTIONS, RollupFamily.SIGNAL, RollupFamily.TELEMETRY)
    }
    phases: list[RetirementPhase] = []
    while (step := retire(database, limit=limit)) is not None:
        assert step.day == DAY.date() and step.retry is None and step.removed <= limit
        phases.append(step.phase)
        assert len(phases) < 40
    assert phases[:2] == [RetirementPhase.DETACHING, RetirementPhase.DETACHED]
    assert phases[-1] is RetirementPhase.DROPPED
    assert not table_exists(database)
    assert set(orphans(database).values()) == {0}
    with database.session() as session:
        # The other packet still has a reception on the next day.
        assert set(session.scalars(select(LogicalPacketRow.id))) == {"crossing"}
        assert set(session.scalars(select(PacketFact.id))) == {"crossing"}
        assert set(session.scalars(select(ReceptionFact.id))) == {"crossing-1"}
        assert read_floors(session).detail == NEXT_DAY
        receipts = prune(session, PruneCategory.RECEIPTS, EXPIRED, release_request)
        assert receipts.removed == 3
        assert set(session.scalars(select(IngestionReceiptRow.id))) == {"crossing-1"}
    assert before == {family: totals(database, family, TODAY) for family in before}
    assert all(rows for rows in before.values())


def test_fixture_evidence_survives_the_retirement_of_its_day(database: Database) -> None:
    prepare(database)
    store(
        database,
        packet("fixture", fixture=True),
        reception("fixture-1", "fixture", at(10), fixture=True),
    )
    while retire(database) is not None:
        pass
    with database.session() as session:
        assert session.get(PacketFact, "fixture") is not None
        assert session.get(ReceptionFact, "fixture-1") is not None


@contextmanager
def long_read(database: Database) -> Generator[None]:
    with database.session("REPEATABLE READ") as reader:
        reader.scalar(select(func.count()).select_from(ObservationHistoryRow))
        yield
        # The earlier snapshot stays complete, whatever the detach has done.
        assert reader.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 4


def test_an_interrupted_detach_never_blocks_readers_and_is_finalized(database: Database) -> None:
    prepare(database)
    day = DAY.date()
    assert retire(database) == RetirementStep(day, RetirementPhase.DETACHING)
    with long_read(database):
        waiting = RetirementStep(day, RetirementPhase.DETACHING, retry="lock_timeout")
        assert retire(database) == waiting
        # PostgreSQL committed the first half, so no new query uses the partition.
        assert not attached(database) and table_exists(database)
        with database.session() as reader:
            reader.execute(text("SET LOCAL lock_timeout = '200ms'"))
            assert reader.scalar(select(func.count()).select_from(ObservationHistoryRow)) == 1
        assert retire(database) == waiting
    assert retire(database) == RetirementStep(day, RetirementPhase.DETACHED)
    with database.session() as session:
        row = session.get(PartitionRetirementRow, day)
        assert row is not None and (row.attempts, row.last_error) == (3, None)
    while retire(database) is not None:
        pass
    assert not table_exists(database) and set(orphans(database).values()) == {0}


def test_a_crash_after_the_detach_continues_from_the_catalog(database: Database) -> None:
    prepare(database)
    retire(database)
    with database.engine.connect() as connection:
        connection = connection.execution_options(isolation_level="AUTOCOMMIT")
        connection.exec_driver_sql(
            "ALTER TABLE observation_history DETACH PARTITION "
            f"{partition_name(DAY.date())} CONCURRENTLY"
        )
    # The detach was never recorded. The next step still finds the detached table.
    step = retire(database)
    assert step is not None and step.phase is RetirementPhase.DETACHED and step.removed > 0
    while retire(database) is not None:
        pass
    assert not table_exists(database) and set(orphans(database).values()) == {0}


def test_only_one_maintainer_detaches_at_a_time(database: Database) -> None:
    prepare(database)
    retire(database)
    with database.session() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": RETIREMENT_LOCK})
        step = retire(database)
        assert step is not None and step.retry == "retirement_busy"
        assert attached(database)
    step = retire(database)
    assert step is not None and step.phase is RetirementPhase.DETACHED


def test_names_and_metrics_outlive_the_history_that_established_them(database: Database) -> None:
    repository = seed(database)
    claims = [
        (at(1), "Alpha", (TelemetryValue("voltage", 4.0, "V"),)),
        (at(2), "Bravo", ()),
        (NEXT_DAY + timedelta(hours=1), None, (TelemetryValue("temperature", 21.5, "C"),)),
    ]
    for index, (received_at, name, metrics) in enumerate(claims):
        data = replace(
            observation(received_at),
            packet_id=100 + index,
            node_claim=NodeClaim(SENDER, name) if name else None,
            telemetry=metrics,
        )
        apply(database, repository, delivery(f"claim-{index}", data))

    def metadata() -> tuple[object, ...]:
        with database.session() as session:
            identity, node = session.get(NodeIdentityRow, NODE), session.get(NodeProjection, NODE)
            assert identity is not None and node is not None
            return node.name, identity.name_at, identity.metadata_at, identity.metrics

    projected = metadata()
    with pytest.raises(MaintenanceBlocked) as blocked:
        fold(database)
    assert blocked.value.reason is BlockedReason.LATE_FENCE_INACTIVE
    set_floors(database, settled_floor=NEXT_DAY)
    with pytest.raises(MaintenanceBlocked) as blocked:
        fold(database, NEXT_DAY + timedelta(seconds=1))
    assert blocked.value.reason is BlockedReason.NOT_SETTLED
    # Each batch continues where the last one stopped, and a finished fold adds nothing.
    assert [fold(database, limit=1) for _ in range(4)] == [1, 1, 0, 0]
    assert metadata() == projected
    with database.session() as session:
        stored = session.get(NodeMetadataBaselineRow, NODE)
        assert stored is not None and (stored.name, stored.name_at) == ("Bravo", at(2))
        assert [metric["name"] for metric in stored.metrics] == ["voltage"]

        session.execute(
            delete(ObservationHistoryRow).where(ObservationHistoryRow.received_at < NEXT_DAY)
        )
        identity, node = session.get(NodeIdentityRow, NODE), session.get(NodeProjection, NODE)
        assert identity is not None and node is not None
        position = restore_baseline(session, identity, node)
        assert position == BaselinePosition(NEXT_DAY, "")
        assert node.name == "Bravo" and len(identity.metrics) == 1
        # The projector's rebuild continues with the rows that history still has.
        for row in session.scalars(select(ObservationHistoryRow)):
            apply_metadata(identity, node, row)
    assert metadata() == projected
