"""A range that separates the copies of a packet uses only the copies inside it."""

from dataclasses import replace
from datetime import datetime, timedelta
from itertools import combinations
from typing import Any

import pytest
from bunnyui.domain.ingestion import MeshObservation, NeighborEntry, NeighborReport, RouteReport
from bunnyui.domain.workspace import TimeRange, WorkspaceQueryTooLarge
from bunnyui.storage import evidence_projection
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import EdgeEvidence, query_edge_evidence
from sqlalchemy import event, text

from backend.tests.evidence.support import all_facts, assert_range_parity
from backend.tests.meshcore import test_projection as meshcore
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

pytestmark = pytest.mark.integration
SENDER = 0x12345678
INSTANT = timedelta(microseconds=1)


def report(seconds: int, **changes: Any) -> MeshObservation:
    """One copy of a packet whose copies carry different parts of its report."""
    data = replace(
        observation(NOW + timedelta(seconds=seconds)),
        native_destination=2,
        packet_type="traceroute",
        port=70,
    )
    return replace(data, **changes)


def store_meshtastic(database: Database) -> list[datetime]:
    repository = seed(database, second_source=True)
    neighbors = NeighborReport(SENDER, (NeighborEntry(9, 5.5),), interval_seconds=14400)
    shorter = RouteReport((3,), (), (), (), 123)
    longer = RouteReport((3, 4), (1.0, 2.0, 3.0), (), (), 123)
    first, second = "fictional-source", "second-source"
    copies = (
        # The first delivery at a gateway supplies its sample, so each edge changes it.
        (first, report(0, rssi_dbm=-91.0, snr_db=1.0)),
        (second, report(60, rssi_dbm=-92.0, snr_db=2.0, neighbors=neighbors)),
        (first, report(120, traceroute=shorter)),
        # The longer path replaces the one above, and the connection differs too.
        (second, report(180, connection="tcp", traceroute=longer)),
        (first, report(240, neighbors=neighbors, gateway_id=0x11111111)),
    )
    for index, (source, data) in enumerate(copies):
        apply(database, repository, delivery(f"copy-{index}", data, source=source))
    return [data.received_at for _source, data in copies]


def store_meshcore(database: Database) -> list[datetime]:
    repository = meshcore.seed(database)
    at = [NOW + timedelta(seconds=30 * index) for index in range(4)]
    copies = (
        (meshcore.COMPANION, replace(meshcore.heard(at[0]), sender_key=None)),
        (meshcore.COMPANION, replace(meshcore.heard(at[1]), rssi_dbm=-92.0, snr_db=2.0)),
        (meshcore.REPEATER, replace(meshcore.logged(at[2]), sender_key=meshcore.SENDER)),
        (meshcore.COMPANION, replace(meshcore.heard(at[3]), rssi_dbm=-94.0, snr_db=4.0)),
    )
    for index, (source, data) in enumerate(copies):
        meshcore.apply(database, repository, meshcore.delivery(f"copy-{index}", data, source))
    return at


@pytest.mark.parametrize(
    "store",
    [
        pytest.param(store_meshtastic, id="meshtastic"),
        pytest.param(store_meshcore, id="meshcore"),
    ],
)
def test_every_range_edge_gives_the_links_of_the_copies_inside(
    database: Database, store: Any
) -> None:
    received: list[datetime] = store(database)
    (packet,) = all_facts(database)["packet_fact"].values()
    first, last = received[0], received[-1]
    assert (packet["first_report_at"], packet["last_report_at"]) == (first, last)
    # The start of a range is inside it and the end is not, so test each exact time.
    edges = sorted({at + step for at in received for step in (-INSTANT, timedelta(), INSTANT)})
    for since, until in combinations(edges, 2):
        evidence = assert_range_parity(database, TimeRange(since, until))
        separated = any(first < edge <= last for edge in (since, until))
        assert evidence.excluded_packets == ((packet["id"],) if separated else ())


def edge_query(
    database: Database, since: datetime, until: datetime, *, fixture_mode: bool = False
) -> EdgeEvidence:
    with database.session("REPEATABLE READ") as session:
        return query_edge_evidence(session, since, until, fixture_mode)


def test_first_delivery_and_its_strength_come_from_inside_the_range(database: Database) -> None:
    received = store_meshtastic(database)
    evidence = edge_query(database, received[1], received[2])
    measured = [row for row in evidence.links if row["evidence"] == "gateway_reported_reception"]
    assert [(row["observed_at"], row["snr_db"], row["rssi_dbm"]) for row in measured] == [
        (received[1], 2.0, -92.0)
    ]
    assert measured[0]["delivery_pairs"] == [{"source": "second-source", "connection": "mqtt"}]


@pytest.mark.parametrize("ingest_class", ["retained", "device_cache"])
def test_packet_without_reportable_copies_has_no_span(
    database: Database, ingest_class: str
) -> None:
    repository = seed(database)
    for seconds in (0, 120):
        item = delivery(f"copy-{seconds}", report(seconds, ingest_class=ingest_class, notes=()))
        apply(database, repository, item)
    (packet,) = all_facts(database)["packet_fact"].values()
    assert packet["first_report_at"] is None and packet["last_report_at"] is None
    edge = NOW + timedelta(seconds=60)
    # A range with two missing bounds would contain every instant.
    assert edge_query(database, edge, edge + timedelta(days=1)) == EdgeEvidence()


@pytest.mark.parametrize(
    ("limit", "value"),
    [
        ("MAX_EDGE_PACKETS", 0),
        ("MAX_EDGE_RECORDS", 1),
        ("MAX_EDGE_JSON_BYTES", 100),
        ("MAX_EDGE_LINKS", 0),
    ],
)
def test_work_beyond_a_budget_is_a_typed_failure(
    database: Database, monkeypatch: pytest.MonkeyPatch, limit: str, value: int
) -> None:
    received = store_meshtastic(database)
    monkeypatch.setattr(evidence_projection, limit, value)
    with pytest.raises(WorkspaceQueryTooLarge, match="range edge"):
        edge_query(database, received[1], received[-1] + INSTANT)
    # A range that separates nothing needs no copies, so no budget applies to it.
    whole = edge_query(database, received[0], received[-1] + INSTANT)
    assert whole == EdgeEvidence()


def test_separated_packets_are_found_through_their_span_index(database: Database) -> None:
    received = store_meshtastic(database)
    statements: list[tuple[str, Any]] = []

    def record(_connection: Any, _cursor: Any, statement: str, parameters: Any, *_: Any) -> None:
        if "tstzrange" in statement:
            statements.append((statement, parameters))

    event.listen(database.engine, "before_cursor_execute", record)
    try:
        edge_query(database, received[1], received[2])
    finally:
        event.remove(database.engine, "before_cursor_execute", record)
    ((statement, parameters),) = statements
    with database.session() as session:
        # So few rows favor other plans. Without them, only a usable index avoids a scan.
        for plan in ("seqscan", "indexscan", "indexonlyscan"):
            session.execute(text(f"SET LOCAL enable_{plan} = off"))
        lines = session.connection().exec_driver_sql("EXPLAIN " + statement, parameters).scalars()
        assert "ix_packet_fact_report_span" in "\n".join(lines)
