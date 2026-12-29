"""Facts follow every classification change in the transaction that makes it."""

import json
from dataclasses import asdict, replace
from datetime import timedelta
from itertools import permutations
from typing import Any

import pytest
from bunnyui.domain.ingestion import (
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import sync_packet_evidence
from bunnyui.storage.evidence_tables import LinkFact, PacketFact, ReceptionFact, TelemetryFact
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.ingestion import read_ingestion
from sqlalchemy import select, text

from backend.tests.data.test_cache_ordering import RADIOS, Radio, at, history, store
from backend.tests.data.test_history_growth import AWAY, HOME
from backend.tests.evidence.support import assert_current
from backend.tests.meshcore import test_advert_authentication as mesh
from backend.tests.meshcore import test_projection as meshcore
from backend.tests.meshcore.test_compatibility import prior_id
from backend.tests.meshcore.test_shared_adverts import shared
from backend.tests.mqtt.test_ingestion import NOW, QUERY, apply, delivery, observation, seed
from backend.tests.mqtt.test_storage_evidence import opaque

pytestmark = pytest.mark.integration
NETWORK = "fictional-network"
SENDER, GATEWAY = 0x12345678, 0x87654321
VOLTAGE = (TelemetryValue("voltage", 3.9, "V"),)


def minutes(value: float) -> timedelta:
    return timedelta(minutes=value)


# Meshtastic


@pytest.mark.parametrize("order", list(permutations("ABR")))
def test_late_anchor_moves_facts_and_removes_replaced_packets(
    database: Database, order: tuple[str, ...]
) -> None:
    repository = seed(database)
    items = {
        "A": replace(opaque(NOW + minutes(8)), rssi_dbm=-70.0),
        "B": replace(observation(NOW + minutes(5)), telemetry=VOLTAGE),
        "R": observation(NOW - minutes(4)),
    }
    for name in order:
        apply(database, repository, delivery(name, items[name], delayed=True))
        # Every intermediate state is complete, not only the last one.
        facts = assert_current(database)
    facts = assert_current(database)
    packets = facts["packet_fact"]
    assert len(packets) == 2
    spans = {(row["first_report_at"], row["last_report_at"]) for row in packets.values()}
    assert spans == {
        (items["R"].received_at, items["B"].received_at),
        (items["A"].received_at, items["A"].received_at),
    }
    (metric,) = facts["telemetry_fact"].values()
    assert (metric["received_at"], metric["counts_as_traffic"]) == (NOW + minutes(5), True)


def test_copy_that_becomes_a_replay_changes_every_fact_it_supports(database: Database) -> None:
    repository = seed(database)
    counted = replace(observation(NOW + minutes(3)), telemetry=VOLTAGE)
    copy = replace(counted, received_at=NOW + minutes(6), gateway_id=0x11111111)
    apply(database, repository, delivery("counted", counted))
    apply(database, repository, delivery("copy", copy))
    before = assert_current(database)
    assert len(before["link_fact"]) == 2
    assert all(row["counts_as_traffic"] for row in before["telemetry_fact"].values())
    apply(database, repository, delivery("anchor", opaque(NOW - minutes(5)), delayed=True))
    after = assert_current(database)
    replays = [row for row in after["reception_fact"].values() if not row["counts_as_traffic"]]
    assert [(row["received_at"], row["evidence"]) for row in replays] == [
        (copy.received_at, "possible_replay")
    ]
    counts = {
        row["received_at"]: row["counts_as_traffic"] for row in after["telemetry_fact"].values()
    }
    assert counts == {counted.received_at: True, copy.received_at: False}
    # The replayed copy supported a link from its own gateway. Nothing supports it now.
    replayed = mesh_node_id(NETWORK, 0x11111111)
    assert all(row["receiver"] != replayed for row in after["link_fact"].values())


def reported() -> MeshObservation:
    return replace(
        observation(),
        native_destination=2,
        packet_type="traceroute",
        port=70,
        neighbors=NeighborReport(SENDER, (NeighborEntry(9, 5.5),), interval_seconds=2**32 - 1),
        traceroute=RouteReport((3,), (5, 7), (), (), 123),
        telemetry=(*VOLTAGE, TelemetryValue("large", 1.0000000200408773e20, "1")),
    )


def test_facts_match_the_records_that_history_supplies_and_keep_saved_ids(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("report", reported()))
    facts = assert_current(database)
    receipt = prior_id("receipt", "fictional-source", "report")
    packet = prior_id("packet", receipt)
    evidence = "gateway_reported_reception"
    assert set(facts["packet_fact"]) == {packet} and set(facts["reception_fact"]) == {receipt}
    assert set(facts["link_fact"]) == {
        prior_id("gateway-link", packet, str(GATEWAY), evidence),
        prior_id("neighbor-link", packet, "0"),
        prior_id("route-link", packet, "forward", "0"),
        prior_id("route-link", packet, "forward", "1"),
    }
    with database.session("REPEATABLE READ") as session:
        batch = read_ingestion(session, QUERY)
    for table, records in (("packet_fact", batch.packets), ("reception_fact", batch.receptions)):
        for record in records:
            row = facts[table][record.id]
            assert {name: row[name] for name in asdict(record)} == asdict(record)
    assert {row.id for row in batch.links} == set(facts["link_fact"])
    # Only the sampled reception has a strength. A report says nothing about this one.
    strengths = {
        (row["evidence"], row["rssi_dbm"], row["protocol"], row["network_id"])
        for row in facts["link_fact"].values()
    }
    assert strengths == {
        (evidence, -90.0, "meshtastic", NETWORK),
        ("reported_neighbor", None, "meshtastic", NETWORK),
        ("traceroute", None, "meshtastic", NETWORK),
    }
    metrics = {row["metric"]: row for row in facts["telemetry_fact"].values()}
    assert metrics["large"]["value"] == 1.0000000200408773e20
    assert (metrics["voltage"]["node_id"], metrics["voltage"]["receipt_id"]) == (
        mesh_node_id(NETWORK, SENDER),
        receipt,
    )


def test_repeated_synchronization_writes_nothing(database: Database) -> None:
    repository = seed(database)
    apply(database, repository, delivery("report", reported()))
    apply(database, repository, delivery("copy", replace(reported(), received_at=NOW + minutes(1))))
    versions = text(
        "SELECT id, xmin::text FROM packet_fact UNION ALL SELECT id, xmin::text FROM reception_fact"
        " UNION ALL SELECT id, xmin::text FROM link_fact"
        " UNION ALL SELECT id, xmin::text FROM telemetry_fact"
    )
    with database.session() as session:
        before = {tuple(row) for row in session.execute(versions)}
        ids = set(session.scalars(select(ObservationHistoryRow.logical_id)))
        # Without rows, the function reads the stored copies itself.
        sync_packet_evidence(session, ids, obsolete=("never-stored",))
        assert {tuple(row) for row in session.execute(versions)} == before


def test_unknown_subject_has_no_metric_and_facts_hold_no_private_content(
    database: Database,
) -> None:
    repository = seed(database)
    canary = b"fictional-private-canary"
    anonymous = replace(observation(), native_sender=None, telemetry=VOLTAGE)
    hidden = replace(opaque(NOW), packet_id=43, ciphertext=canary)
    apply(database, repository, delivery("anonymous", anonymous))
    apply(database, repository, delivery("hidden", hidden))
    facts = assert_current(database)
    assert facts["telemetry_fact"] == {}
    with database.session() as session:
        saved = [row.payload for row in session.scalars(select(IngestionReceiptRow))]
    # The receipt keeps the opaque bytes, so their absence below is meaningful.
    assert canary.hex() in json.dumps(saved)
    exposed = json.dumps(facts, default=str)
    assert canary.hex() not in exposed and canary.decode() not in exposed
    assert "a" * 64 not in exposed and "b" * 64 not in exposed


def test_fact_columns_are_exactly_the_shared_contract() -> None:
    columns: dict[Any, str] = {
        PacketFact: "id protocol network_id sender destination packet_id packet_type provenance "
        "fixture first_report_at last_report_at",
        ReceptionFact: "id packet source_id receiver received_at connection ingest_class "
        "decode_state authenticity via_mqtt rssi_dbm snr_db evidence counts_as_traffic "
        "updates_sender_last_heard fixture",
        LinkFact: "id packet observed_at transmitter receiver reporter source_id evidence snr_db "
        "rssi_dbm provenance connection report_interval_seconds delivery_pairs protocol "
        "network_id fixture",
        TelemetryFact: "id packet receipt_id received_at network_id node_id metric value unit "
        "fixture counts_as_traffic",
    }
    for model, names in columns.items():
        assert {column.name for column in model.__table__.columns} == set(names.split())
        assert not model.__table__.foreign_keys


# MeshCore


@pytest.mark.parametrize("offsets", [(0, 90, 120, 121), (0, 100, 200, 300)])
def test_meshcore_facts_follow_every_regrouping(
    database: Database, offsets: tuple[int, ...]
) -> None:
    repository = meshcore.seed(database)
    for index, order in enumerate(permutations(offsets)):
        digest = f"{index:064x}"
        for offset in order:
            data = replace(
                meshcore.heard(NOW + timedelta(seconds=offset)),
                fingerprint=digest,
                telemetry=VOLTAGE,
            )
            meshcore.apply(database, repository, meshcore.delivery(f"{index}-{offset}", data))
        if index % 6 == 0:
            assert_current(database)
    facts = assert_current(database)
    assert len(facts["reception_fact"]) == len(facts["telemetry_fact"]) == 24 * len(offsets)


def test_meshcore_link_strength_comes_from_the_copy_that_it_samples(database: Database) -> None:
    repository = meshcore.seed(database)
    # The first copy at this receiver names no sender, so it cannot support the link.
    unnamed = replace(meshcore.heard(), sender_key=None, rssi_dbm=-40.0, snr_db=1.0)
    named = replace(meshcore.heard(NOW + timedelta(seconds=5)), rssi_dbm=-95.0, snr_db=2.0)
    for id, data in (("unnamed", unnamed), ("named", named)):
        meshcore.apply(database, repository, meshcore.delivery(id, data))
    facts = assert_current(database)
    (link,) = facts["link_fact"].values()
    assert (link["rssi_dbm"], link["snr_db"]) == (-95.0, 2.0)
    assert link["observed_at"] == named.received_at
    assert (link["protocol"], link["network_id"]) == ("meshcore", meshcore.NETWORK)


@pytest.mark.parametrize("shared_first", [True, False])
def test_shared_copy_counts_without_showing_that_its_sender_was_heard(
    database: Database, shared_first: bool
) -> None:
    repository = mesh.seed(database)
    payload = mesh.advert()
    items = [
        ("direct", mesh.heard(payload, at=NOW - minutes(1)), mesh.COMPANION),
        ("shared", shared(payload), mesh.REPEATER),
    ]
    for id, data, source in reversed(items) if shared_first else items:
        mesh.apply(database, repository, id, data, source=source)
    receptions = assert_current(database)["reception_fact"].values()
    assert all(row["counts_as_traffic"] for row in receptions)
    assert {row["source_id"]: row["updates_sender_last_heard"] for row in receptions} == {
        mesh.COMPANION: True,
        mesh.REPEATER: False,
    }


# Cached records


@RADIOS
def test_cached_repeat_has_facts_only_after_it_enters_history(
    database: Database, radio: Radio
) -> None:
    repository = radio.seed(database)
    for offset in (0, 10, 20):
        store(database, repository, radio, offset, HOME)
    receptions = assert_current(database)["reception_fact"].values()
    # Two unchanged repeats were admitted, and they describe nothing new.
    assert [row["received_at"] for row in receptions] == [at(0)]
    store(database, repository, radio, 5, AWAY)
    assert [offset for offset, _ in history(database)] == [0, 5, 10]
    facts = assert_current(database)
    receptions = facts["reception_fact"].values()
    assert {row["received_at"] for row in receptions} == {at(0), at(5), at(10)}
    assert {row["ingest_class"] for row in receptions} == {"device_cache"}
    assert not any(row["counts_as_traffic"] for row in receptions)
    # Cached records describe a node. They are never evidence of a link or of traffic.
    assert facts["link_fact"] == {}
    assert all(row["first_report_at"] is None for row in facts["packet_fact"].values())
