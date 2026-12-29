"""One stored power state across live, cached, late, and reclassified telemetry."""

from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation, TelemetryValue
from bunnyui.domain.sources import NodeMetric, mesh_node_id
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2
from sqlalchemy import select

from backend.tests.data.test_history_growth import NETWORK, SENDER, SOURCE, project
from backend.tests.direct.test_session import PEER, consume, ready
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

pytestmark = pytest.mark.integration
NODE = mesh_node_id(NETWORK, SENDER)
CHARGE = TelemetryValue("battery_level", 0.55, "1")
EXTERNAL = TelemetryValue("external_power", 1.0, "bool")
VOLTAGE = TelemetryValue("voltage", 4.0, "V")
CHANGES = pytest.mark.parametrize(
    ("before", "after"),
    [
        pytest.param(CHARGE, EXTERNAL, id="55-to-101"),
        pytest.param(EXTERNAL, CHARGE, id="101-to-55"),
    ],
)


def at(minutes: int) -> datetime:
    return NOW + timedelta(minutes=minutes)


def report(minutes: int, *metrics: TelemetryValue, ingest_class: str = "live") -> MeshObservation:
    return replace(
        observation(at(minutes)),
        packet_id=1000 + minutes,
        packet_type="telemetry",
        port=67,
        ingest_class=ingest_class,
        telemetry=metrics,
    )


def telemetry(database: Database) -> dict[str, NodeMetric]:
    return {row.name: row for row in PostgresSourceRepository(database).node_data(NODE).telemetry}


@CHANGES
def test_new_power_report_replaces_the_other_one(
    database: Database, before: TelemetryValue, after: TelemetryValue
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("before", report(0, before, VOLTAGE)))
    assert telemetry(database).keys() == {before.name, "voltage"}
    apply(database, repository, delivery("after", report(5, after)))
    metrics = telemetry(database)
    assert metrics.keys() == {after.name, "voltage"}
    assert (metrics[after.name].value, metrics[after.name].received_at) == (after.value, at(5))
    # Other telemetry keeps its own value and age.
    assert metrics["voltage"].received_at == at(0)


@CHANGES
def test_late_power_report_does_not_reappear(
    database: Database, before: TelemetryValue, after: TelemetryValue
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("after", report(5, after)))
    apply(database, repository, delivery("before", report(0, before, VOLTAGE), delayed=True))
    metrics = telemetry(database)
    assert metrics.keys() == {after.name, "voltage"}
    assert metrics[after.name].received_at == at(5)


@CHANGES
@pytest.mark.parametrize("cached_first", [False, True])
def test_cached_power_report_never_displaces_a_live_one(
    database: Database, before: TelemetryValue, after: TelemetryValue, cached_first: bool
) -> None:
    repository = seed(database)
    live = delivery("live", report(0, before))
    cached = delivery("cached", report(5, after, VOLTAGE, ingest_class="device_cache"))
    for item in (cached, live) if cached_first else (live, cached):
        apply(database, repository, item)
    metrics = telemetry(database)
    assert metrics.keys() == {before.name, "voltage"}
    assert metrics[before.name].ingest_class == "live"
    assert metrics[before.name].received_at == at(0)
    # The cached record still fills an attribute that nothing else reported.
    assert metrics["voltage"].ingest_class == "device_cache"


@CHANGES
def test_cached_power_reports_fill_an_unknown_state_only_once(
    database: Database, before: TelemetryValue, after: TelemetryValue
) -> None:
    repository = seed(database)
    for minutes, metric in ((0, before), (5, after)):
        data = report(minutes, metric, ingest_class="device_cache")
        apply(database, repository, delivery(f"cached-{minutes}", data))
    assert telemetry(database).keys() == {before.name}


def test_state_that_an_earlier_build_stored_twice_heals_on_the_next_report(
    database: Database,
) -> None:
    repository = seed(database)
    apply(database, repository, delivery("external", report(0, EXTERNAL)))
    with database.session() as session:
        identity = session.get(NodeIdentityRow, NODE)
        assert identity is not None
        (external,) = identity.metrics
        charge = {**external, "name": "battery_level", "value": 0.55, "unit": "1"}
        identity.metrics = [{**charge, "received_at": at(5).isoformat()}, external]
    # This report is newer than one entry, but not than the state they describe together.
    apply(database, repository, delivery("late", report(3, EXTERNAL), delayed=True))
    assert telemetry(database)["external_power"].received_at == at(0)
    apply(database, repository, delivery("current", report(10, EXTERNAL)))
    metrics = telemetry(database)
    assert metrics.keys() == {"external_power"}
    assert metrics["external_power"].received_at == at(10)


def test_rebuilt_metadata_keeps_one_power_state(database: Database) -> None:
    repository = seed(database)
    charged = replace(report(3, CHARGE), packet_id=60)
    apply(database, repository, delivery("charged", charged))
    apply(database, repository, delivery("external", report(4, EXTERNAL)))
    copy = replace(charged, received_at=at(6))
    apply(database, repository, delivery("copy", copy))
    assert telemetry(database).keys() == {"battery_level"}
    anchor = replace(
        observation(at(-5)),
        packet_id=60,
        packet_type="encrypted",
        port=None,
        decode_state="encrypted_no_matching_key",
        fingerprint_kind="ciphertext",
        fingerprint="b" * 64,
    )
    result = apply(database, repository, delivery("late-anchor", anchor, delayed=True))
    assert result["metadata_complete"]
    # The later charge was a replay, so the external power report is the newest one.
    metrics = telemetry(database)
    assert metrics.keys() == {"external_power"}
    assert metrics["external_power"].received_at == at(4)


def start_generation(database: Database, generation: int) -> None:
    with database.session() as session:
        source = session.get(SourceConfigurationRow, SOURCE)
        assert source is not None
        source.generation = generation
        session.add(
            SourceGenerationRow(
                source_id=SOURCE,
                generation=generation,
                network_id=NETWORK,
                revision=source.revision,
                started_at=NOW,
            )
        )


def test_cached_power_changes_persist_across_new_processes_and_generations(
    database: Database,
) -> None:
    assert PEER == SENDER
    seed(database)
    for index, level in enumerate((55, 55, 101, 101, 55)):
        generation = 8 + index
        start_generation(database, generation)
        # Neither the radio session nor the repository remembers the previous process.
        radio, repository = ready(), PostgresIngestionRepository(database)
        node = mesh_pb2.NodeInfo(num=PEER)
        node.device_metrics.battery_level = level
        (value,) = consume(radio, mesh_pb2.FromRadio(node_info=node), at(index))
        id = f"process-{index}"
        item = IngestionDelivery(SOURCE, generation, generation, NETWORK, id, value)
        assert not repository.append(item).duplicate
        project(database)
    with database.session() as session:
        rows = session.scalars(
            select(ObservationHistoryRow).order_by(ObservationHistoryRow.received_at)
        )
        stored = [
            (row.received_at, metric["name"], round(metric["value"], 6))
            for row in rows
            for metric in row.payload["telemetry"]
        ]
    assert stored == [
        (at(0), "battery_level", 0.55),
        (at(2), "external_power", 1.0),
        (at(4), "battery_level", 0.55),
    ]
