"""Revision 12 refuses a downgrade that would discard the last copy of anything."""

from datetime import timedelta

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.rollups import RollupFamily
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import Base
from bunnyui.storage.retention import PruneCategory
from bunnyui.storage.retention_tables import MaintenanceStateRow, PartitionRetirementRow
from sqlalchemy import select, text

from backend.tests.evidence.support import downgrade
from backend.tests.maintenance_ingestion.support import open_day
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed
from backend.tests.retention.support import (
    DAY,
    EXPIRED,
    NEXT_DAY,
    TODAY,
    at,
    count,
    set_floors,
    settle,
    store,
    store_history,
    store_node,
    totals,
)
from backend.tests.retention.test_pruning import run, stored_receipts
from backend.tests.retention.test_retirement import fold, retire

pytestmark = pytest.mark.integration
BEFORE = "20261224_11"

type Contents = tuple[set[tuple[object, ...]], set[str], dict[str, list[str]]]


def contents(database: Database) -> Contents:
    """Read the columns, the indexes, and every stored row of the application's tables."""
    with database.session() as session:
        columns = session.execute(
            text(
                "SELECT table_name, column_name, data_type, is_nullable "
                "FROM information_schema.columns WHERE table_schema = current_schema()"
            )
        )
        shape = {tuple(row) for row in columns}
        indexes = set(
            session.scalars(
                text("SELECT indexdef FROM pg_indexes WHERE schemaname = current_schema()")
            )
        )
        rows = {
            name: sorted(repr(tuple(row)) for row in session.execute(select(table)))
            for name, table in Base.metadata.tables.items()
        }
    return shape, indexes, rows


def assert_refused(database: Database, reason: str) -> None:
    before = contents(database)
    with pytest.raises(RuntimeError, match=reason):
        downgrade(database, BEFORE)
    assert database.schema_ready()
    assert contents(database) == before


def test_a_compacted_receipt_prevents_the_downgrade(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("compacted", observation()))
    set_floors(database, late_floor=NOW + timedelta(days=1), settled_floor=NOW + timedelta(days=1))
    later = utc_now() + timedelta(days=9)
    assert run(database, PruneCategory.RECEIPT_PAYLOADS, later) == 1
    assert stored_receipts(database) == {"compacted": False}
    assert_refused(database, "compacted receipts")


def test_retired_history_prevents_the_downgrade_after_its_receipts_expire(
    database: Database,
) -> None:
    store(database)
    with database.session() as session:
        store_node(session)
        store_history(session, "only", [at(10)])
    open_day(database, NEXT_DAY)
    set_floors(database)
    settle(database, EXPIRED)
    fold(database)
    while retire(database) is not None:
        pass
    assert run(database, PruneCategory.RECEIPTS, EXPIRED) == 1
    # Nothing here is compacted. Only the summaries still describe the retired day.
    assert count(database, IngestionReceiptRow) == count(database, ObservationHistoryRow) == 0
    summaries = {
        family: totals(database, family, TODAY)
        for family in (RollupFamily.RECEPTIONS, RollupFamily.SIGNAL, RollupFamily.TELEMETRY)
    }
    assert all(summaries.values())
    assert_refused(database, "retired history")
    assert summaries == {family: totals(database, family, TODAY) for family in summaries}


@pytest.mark.parametrize("evidence", ["floor", "retirement"])
def test_either_record_of_a_retirement_prevents_the_downgrade(
    database: Database, evidence: str
) -> None:
    if evidence == "floor":
        set_floors(database, detail_floor=NEXT_DAY)
    else:
        store(
            database,
            PartitionRetirementRow(
                day=DAY.date(),
                phase="dropped",
                attempts=1,
                last_error=None,
                started_at=EXPIRED,
                updated_at=EXPIRED,
            ),
        )
    assert_refused(database, "retired history")


def test_a_downgrade_without_lost_detail_still_works(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("kept", observation()))
    before = contents(database)
    downgrade(database, BEFORE)
    assert database.schema_ready(BEFORE)
    migrate(database)
    assert database.schema_ready()
    shape, indexes, rows = contents(database)
    assert (shape, indexes) == before[:2]
    for name in ("ingestion_receipt", "observation_history", "packet_fact", "reception_fact"):
        assert rows[name] == before[2][name]
    with database.session() as session:
        assert session.scalars(select(MaintenanceStateRow.detail_revision)).one() == 0
