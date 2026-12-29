"""Revision 10's references to cached records that were admitted before the upgrade."""

import tracemalloc
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from alembic import command
from alembic.config import Config
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.storage.database import SCHEMA_REVISION, Database
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    CachedSnapshotRow,
    IngestionReceiptRow,
    ObservationHistoryRow,
    PositionCandidateRow,
    ingestion_identity,
)
from bunnyui.storage.migrations import migrate
from sqlalchemy import Table, delete, func, insert, inspect, select

from backend.tests.data.test_cache_ordering import (
    MESHTASTIC,
    RADIOS,
    Radio,
    at,
    history,
    position_as_of,
    receipt_row,
    references,
    store,
)
from backend.tests.data.test_history_growth import AWAY, HOME, MEBIBYTE, NETWORK, SOURCE
from backend.tests.meshcore.test_compatibility import schema_at

pytestmark = pytest.mark.integration
BEFORE = "20261224_09"
REPEATS = 1_200


def downgrade(database: Database) -> None:
    configuration = Config()
    configuration.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    with database.engine.begin() as connection:
        configuration.attributes["connection"] = connection
        command.downgrade(configuration, BEFORE)


def receipts(database: Database) -> list[tuple[str, datetime | None, dict[str, Any]]]:
    with database.session() as session:
        rows = session.execute(
            select(
                IngestionReceiptRow.id,
                IngestionReceiptRow.projected_at,
                IngestionReceiptRow.payload,
            ).order_by(IngestionReceiptRow.id)
        )
        result: list[tuple[str, datetime | None, dict[str, Any]]] = []
        for id, projected_at, payload in rows:
            assert payload is not None
            result.append((id, projected_at, payload))
        return result


def cached_receipt(
    index: int, *, projected: bool = True, drop_reason: str | None = None
) -> dict[str, Any]:
    received_at = at(1) + timedelta(seconds=index)
    name = f"repeat-{index}"
    payload = encode_observation(MESHTASTIC.record(0, HOME))
    return dict(
        id=ingestion_identity("receipt", SOURCE, name),
        source_id=SOURCE,
        receipt_id=name,
        generation=7,
        origin_generation=7,
        network_id=NETWORK,
        received_at=received_at,
        ingest_class="device_cache",
        payload={**payload, "received_at": received_at.isoformat()},
        projected_at=received_at if projected else None,
        drop_reason=drop_reason,
    )


@RADIOS
def test_upgrade_refers_to_earlier_repeats_without_changing_them(
    database: Database, radio: Radio
) -> None:
    with schema_at(database, SCHEMA_REVISION) as candidate:
        repository = radio.seed(candidate)
        for minutes in (0, 10, 20):
            store(candidate, repository, radio, minutes, HOME)
        expected = [(0, True), (10, False), (20, False)]
        assert references(candidate) == expected
        admitted, stored = receipts(candidate), history(candidate)
        key = inspect(candidate.engine).get_pk_constraint("cached_receipt")
        # Every lookup depends on this order.
        assert key["constrained_columns"] == ["cache_key", "received_at", "order_id"]

        first_id = receipt_row(candidate, "minute-0").id
        downgrade(candidate)
        assert candidate.schema_ready(BEFORE)
        assert not inspect(candidate.engine).has_table("cached_receipt")
        with candidate.session() as session:
            # Revision 09 finds the last record in history again.
            remembered = session.scalars(select(CachedSnapshotRow.receipt_id)).all()
        assert remembered == [first_id]

        migrate(candidate)
        assert candidate.schema_ready()
        assert references(candidate) == expected
        assert receipts(candidate) == admitted and history(candidate) == stored
        # A change that arrives after the upgrade finds a repeat from before it.
        store(candidate, repository, radio, 5, AWAY)
        assert [minutes for minutes, _ in history(candidate)] == [0, 5, 10]
        assert position_as_of(candidate, radio, 7) == (AWAY.latitude, at(5))
        assert position_as_of(candidate, radio, 21) == (HOME.latitude, at(10))


@RADIOS
def test_upgrade_does_not_let_an_unrestored_repeat_hide_the_next_record(
    database: Database, radio: Radio
) -> None:
    with schema_at(database, SCHEMA_REVISION) as candidate:
        repository = radio.seed(candidate)
        for minutes, sample in ((0, HOME), (10, HOME), (20, HOME), (5, AWAY)):
            store(candidate, repository, radio, minutes, sample)
        downgrade(candidate)
        with candidate.session() as session:
            # Revision 09 stored the late change alone.
            for model in (ObservationHistoryRow, PositionCandidateRow):
                session.execute(delete(model).where(model.received_at == at(10)))
        migrate(candidate)
        assert references(candidate) == [(0, True), (5, True)]
        assert position_as_of(candidate, radio, 21) == (AWAY.latitude, at(5))
        store(candidate, repository, radio, 30, HOME)
        assert [minutes for minutes, _ in history(candidate)] == [0, 5, 30]
        assert position_as_of(candidate, radio, 31) == (HOME.latitude, at(30))


def test_backfill_streams_every_finished_cached_receipt(database: Database) -> None:
    with schema_at(database, SCHEMA_REVISION) as candidate:
        repository = MESHTASTIC.seed(candidate)
        store(candidate, repository, MESHTASTIC, 0, HOME)
        downgrade(candidate)
        with candidate.session() as session:
            session.execute(
                insert(cast(Table, IngestionReceiptRow.__table__)),
                [cached_receipt(index) for index in range(REPEATS)],
            )
            # Pending work adds its own reference later, and a dropped record has none.
            session.execute(
                insert(cast(Table, IngestionReceiptRow.__table__)).values(
                    **cached_receipt(REPEATS, projected=False)
                )
            )
            session.execute(
                insert(cast(Table, IngestionReceiptRow.__table__)).values(
                    **cached_receipt(REPEATS + 1, drop_reason="identity_record_budget")
                )
            )
        tracemalloc.start()
        try:
            migrate(candidate)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        assert peak < 64 * MEBIBYTE
        with candidate.session() as session:
            count = session.scalar(select(func.count()).select_from(CachedReceiptRow))
            keys = session.scalar(select(func.count(CachedReceiptRow.cache_key.distinct())))
            stored = session.scalars(
                select(CachedReceiptRow.receipt_id).where(CachedReceiptRow.in_history)
            ).all()
        assert (count, keys) == (REPEATS + 1, 1)
        assert stored == [receipt_row(candidate, "minute-0").id]
