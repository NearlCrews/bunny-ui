"""A busy window is counted in PostgreSQL, and its raw JSON never reaches the app."""

import json
import tracemalloc
from collections.abc import Generator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.workspace import TimeRange, WorkspaceQuery, WorkspaceQueryTooLarge
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_tables import PacketFact, ReceptionFact
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.ingestion import ensure_ingestion_partitions, read_ingestion
from bunnyui.storage.observations import PostgresObservationRepository
from sqlalchemy import (
    ColumnElement,
    String,
    Subquery,
    cast,
    event,
    func,
    insert,
    literal,
    null,
    select,
    text,
)
from sqlalchemy.orm import Session

from backend.tests.mqtt.test_ingestion import NOW, observation

pytestmark = pytest.mark.integration
QUERY = WorkspaceQuery(range=TimeRange(NOW - timedelta(minutes=1), NOW + timedelta(minutes=1)))
MEBIBYTE = 1024 * 1024
COPIES = 4
SIZES = pytest.mark.parametrize("rows,padding", [(60_000, 0), (500, 24_000)])


def store_history(database: Database, rows: int, padding: int) -> None:
    payload = encode_observation(observation(NOW))
    if padding:
        # A legacy or future normalized record can be large without containing a body.
        payload["notes"] = ["synthetic-metadata-" + "x" * padding]
    with database.session() as session:
        ensure_ingestion_partitions(session, (NOW.date(),))
        session.execute(
            text("""INSERT INTO observation_history
                (received_at,receipt_id,network_id,source_id,native_sender,packet_id,
                 logical_id,counts_as_traffic,possible_replay,notes,payload)
                SELECT :at, 'query-budget-' || n, 'synthetic', 'synthetic', 42, n,
                    'query-budget-' || n, true, false, '[]'::jsonb, CAST(:payload AS jsonb)
                FROM generate_series(1, CAST(:rows AS integer)) AS n"""),
            {"at": NOW, "rows": rows, "payload": json.dumps(payload)},
        )


def store_facts(database: Database, rows: int) -> None:
    """Describe the same receptions as facts, with several copies of each packet."""

    def numbered(count: int) -> Subquery:
        return select(func.generate_series(0, count - 1).label("n")).subquery()

    packet, reception = numbered(rows // COPIES), numbered(rows)

    def name(number: ColumnElement[Any]) -> ColumnElement[Any]:
        return literal("query-budget-").concat(cast(number, String))

    packets = {
        "id": name(packet.c.n),
        "protocol": literal("meshtastic"),
        "network_id": literal("synthetic"),
        "sender": literal("unresolved:synthetic"),
        "destination": null(),
        "packet_id": null(),
        "packet_type": literal("text_message"),
        "provenance": literal("Fictional growth"),
        "fixture": literal(False),
        "first_report_at": literal(NOW),
        "last_report_at": literal(NOW),
    }
    receptions = {
        "id": name(reception.c.n),
        "packet": name(reception.c.n % (rows // COPIES)),
        "source_id": literal("synthetic"),
        "receiver": null(),
        "received_at": literal(NOW),
        "connection": literal("mqtt"),
        "ingest_class": literal("live"),
        "decode_state": literal("decoded_by_gateway"),
        "authenticity": literal("broker_reported"),
        "via_mqtt": literal(False),
        "rssi_dbm": null(),
        "snr_db": null(),
        "evidence": literal("gateway_reported_reception"),
        "counts_as_traffic": literal(True),
        "updates_sender_last_heard": literal(True),
        "fixture": literal(False),
    }
    with database.session() as session:
        session.execute(insert(PacketFact).from_select(list(packets), select(*packets.values())))
        session.execute(
            insert(ReceptionFact).from_select(list(receptions), select(*receptions.values()))
        )


@contextmanager
def loaded_history() -> Generator[list[str]]:
    loaded: list[str] = []

    def observed(_session: Session, instance: object) -> None:
        if isinstance(instance, ObservationHistoryRow):
            loaded.append(instance.receipt_id)

    event.listen(Session, "loaded_as_persistent", observed)
    tracemalloc.start()
    try:
        yield loaded
    finally:
        tracemalloc.stop()
        event.remove(Session, "loaded_as_persistent", observed)


@SIZES
def test_busy_window_has_exact_totals_without_loading_history(
    database: Database, rows: int, padding: int
) -> None:
    store_history(database, rows, padding)
    store_facts(database, rows)
    with loaded_history() as loaded:
        result = PostgresObservationRepository(database).read_workspace(QUERY)
        _, peak = tracemalloc.get_traced_memory()
    assert loaded == []
    # This includes the first compilation of every workspace statement.
    assert peak < 16 * MEBIBYTE
    statistics = result.statistics
    assert (statistics.logical_packets, statistics.receptions) == (rows // COPIES, rows)
    assert sum(bucket.receptions for bucket in result.timeline) == rows
    assert result.bounds.total_traffic == rows // COPIES
    assert len(result.traffic) == min(200, rows // COPIES)
    assert all(row.reception_count == len(row.receptions) == COPIES for row in result.traffic)


@SIZES
def test_complete_record_reader_rejects_row_or_byte_growth_before_loading_history(
    database: Database, rows: int, padding: int
) -> None:
    """The reader that returns whole records keeps its own limits."""
    store_history(database, rows, padding)
    with loaded_history() as loaded:
        with pytest.raises(WorkspaceQueryTooLarge), database.session("REPEATABLE READ") as session:
            read_ingestion(session, QUERY)
        _, peak = tracemalloc.get_traced_memory()
    assert loaded == []
    assert peak < 8 * MEBIBYTE
