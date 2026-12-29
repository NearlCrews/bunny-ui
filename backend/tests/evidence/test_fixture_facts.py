"""Authored fixture records become facts that live reads can omit."""

from dataclasses import asdict, replace

import pytest
from bunnyui.domain.workspace import DEFAULT_RANGE, REFERENCE_TIME, ReplayBatch
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import (
    EdgeEvidence,
    install_fixture_evidence,
    query_edge_evidence,
)
from bunnyui.storage.ingestion import read_ingestion
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui_fixture import fixture_batch
from bunnyui_fixture.replay import replay_batch

from backend.tests.data.test_history_growth import project
from backend.tests.evidence.support import all_facts, assert_current, comparable, read_facts
from backend.tests.mqtt.test_ingestion import NOW, QUERY, apply, delivery, observation, seed

pytestmark = pytest.mark.integration


def test_projected_fixture_keeps_every_authored_record(database: Database) -> None:
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(fixture_batch(), "first")
    project(database)
    facts = assert_current(database)
    batch = replay_batch()
    assert all(row["fixture"] for rows in facts.values() for row in rows.values())
    for table, records in (("packet_fact", batch.packets), ("reception_fact", batch.receptions)):
        assert set(facts[table]) == {record.id for record in records}
        for record in records:
            row = facts[table][record.id]
            assert {name: row[name] for name in asdict(record)} == asdict(record)
    # Fixture links are authored, so no packet supports them and no edge can change them.
    expected = {
        id: {
            **row,
            "packet": None,
            "rssi_dbm": None,
            "protocol": "meshtastic",
            "network_id": "fixture-meshtastic",
            "fixture": True,
        }
        for id, row in comparable(batch.links).items()
    }
    assert facts["link_fact"] == expected
    assert all(row["first_report_at"] is None for row in facts["packet_fact"].values())
    links, edges = read_facts(database, DEFAULT_RANGE, fixture_mode=True)
    assert edges == EdgeEvidence()
    assert set(links) == {
        row.id for row in batch.links if DEFAULT_RANGE.since <= row.observed_at < REFERENCE_TIME
    }
    assert read_facts(database, DEFAULT_RANGE) == ({}, EdgeEvidence())
    repository.submit_fixture(fixture_batch(), "second")
    project(database)
    assert all_facts(database) == facts


def test_fixture_records_never_replace_live_facts(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("live", observation()))
    before = all_facts(database)
    with database.session("REPEATABLE READ") as session:
        live = read_ingestion(session, QUERY)
    claimed = ReplayBatch(
        packets=tuple(replace(row, provenance="authored") for row in live.packets),
        receptions=tuple(replace(row, evidence="authored") for row in live.receptions),
        links=tuple(replace(row, evidence="authored") for row in live.links),
    )
    with database.session() as session:
        install_fixture_evidence(session, claimed)
    assert all_facts(database) == before


def test_edge_query_omits_a_fixture_packet_unless_fixtures_are_shown(database: Database) -> None:
    """A fixture packet has no span today, so give one a span to test the condition itself."""
    repository = seed(database)
    for minute in (0, 2):
        data = observation(NOW.replace(minute=minute))
        apply(database, repository, delivery(f"copy-{minute}", data))
    (packet,) = all_facts(database)["packet_fact"]
    edge = NOW.replace(minute=1)
    with database.session() as session:
        assert query_edge_evidence(session, edge, NOW.replace(hour=20), False).excluded_packets == (
            packet,
        )
        session.connection().exec_driver_sql("UPDATE packet_fact SET fixture = true")
        assert query_edge_evidence(session, edge, NOW.replace(hour=20), False) == EdgeEvidence()
        shown = query_edge_evidence(session, edge, NOW.replace(hour=20), True)
        assert shown.excluded_packets == (packet,)


def test_link_from_an_unknown_node_is_stored_without_a_guessed_network(
    database: Database,
) -> None:
    seed(database)
    link = replace(replay_batch().links[0], transmitter="fictional-missing-node")
    with database.session() as session:
        install_fixture_evidence(session, ReplayBatch(links=(link,)))
    row = all_facts(database)["link_fact"][link.id]
    assert (row["protocol"], row["network_id"]) == ("unknown", "unknown")
