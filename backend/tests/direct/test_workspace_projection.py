"""Actual PostgreSQL provenance across direct transports, MQTT, and local reports."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import MqttSettings, mesh_node_id
from bunnyui.domain.workspace import (
    ConnectionType,
    LinkRecord,
    ReplayBatch,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion import PostgresIngestionRepository, read_ingestion
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.replay import decode_replay, encode_replay
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceCoverageRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import select

pytestmark = pytest.mark.integration
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
PERIOD = TimeRange(NOW - timedelta(hours=1), NOW + timedelta(hours=1))
QUERY = WorkspaceQuery(range=PERIOD)
LOCAL, PEER = 0x01020304, 0x05060708
DIRECT, MQTT = "fictional-direct", "fictional-mqtt"


def project(database: Database) -> None:
    with Projector(database) as projector:
        while projector.run_once():
            pass


def seed(
    database: Database, *, mqtt: bool = False
) -> tuple[str, SourceService, RuntimeSource, RuntimeSource | None]:
    service = SourceService(PostgresSourceRepository(database), None)
    network = service.create_network("Fictional mixed mesh", "fixture", uuid4().hex)
    saved = service.save_direct_source(
        DirectSettings(
            "Fictional TCP",
            network.id,
            "tcp",
            "radio.example.invalid",
            f"!{LOCAL:08x}",
            enabled=True,
        ),
        "fixture",
        uuid4().hex,
        source_id=DIRECT,
    )
    runtime = SourceRuntimeRepository(database)
    direct = runtime.start_generation(DIRECT, saved.revision)
    broker = None
    if mqtt:
        saved = service.save_source(
            MqttSettings(
                "Fictional MQTT",
                network.id,
                "broker.example.invalid",
                ("fictional/#",),
                enabled=True,
            ),
            None,
            "fixture",
            uuid4().hex,
            source_id=MQTT,
        )
        broker = runtime.start_generation(MQTT, saved.revision)
    project(database)
    with database.session() as session:
        for source in (DIRECT, MQTT) if mqtt else (DIRECT,):
            session.add(
                SourceCoverageRow(
                    id=str(uuid4()),
                    source_id=source,
                    since=PERIOD.since,
                    until=PERIOD.until,
                    state="connected",
                    note="Fictional observed coverage",
                    dropped_count=0,
                )
            )
    return network.id, service, direct, broker


def observation(**changes: object) -> MeshObservation:
    data = MeshObservation(
        NOW,
        PEER,
        0xFFFFFFFF,
        100,
        LOCAL,
        "Fictional",
        "nodeinfo",
        4,
        "decoded_by_radio",
        "radio_reported",
        "live",
        False,
        3,
        3,
        -70,
        7.5,
        "a" * 64,
        "decoded_payload",
        connection="tcp",
        node_claim=NodeClaim(PEER, "Fictional Peer"),
    )
    return replace(data, **changes)


def append(
    database: Database, source: RuntimeSource, data: MeshObservation, *, delayed: bool = False
) -> None:
    PostgresIngestionRepository(database).append(
        IngestionDelivery(
            source.id,
            source.generation,
            source.generation,
            source.settings.network_id,
            uuid4().hex,
            data,
            delayed,
            source.epoch,
        )
    )


def test_connection_union_survives_transport_changes_and_config_is_only_a_fallback(
    database: Database,
) -> None:
    network, service, direct, _ = seed(database)
    append(database, direct, observation())
    bluetooth = DirectSettings(
        "Fictional BLE",
        network,
        "ble",
        "AA:BB:CC:DD:EE:01",
        f"!{LOCAL:08x}",
        enabled=True,
    )
    changed = service.save_direct_source(bluetooth, "fixture", uuid4().hex, DIRECT, 1)
    second = SourceRuntimeRepository(database).start_generation(DIRECT, changed.revision)
    append(
        database,
        second,
        observation(
            connection="bluetooth",
            packet_id=101,
            received_at=NOW + timedelta(seconds=1),
        ),
    )
    service.save_direct_source(
        replace(bluetooth, transport="serial", endpoint="/dev/fictional"),
        "fixture",
        uuid4().hex,
        DIRECT,
        2,
    )
    service.save_direct_source(
        replace(bluetooth, name="Fictional empty BLE", expected_node_id="!11111111", enabled=False),
        "fixture",
        uuid4().hex,
        source_id="fictional-empty",
    )
    project(database)
    views = PostgresObservationRepository(database)
    full = views.read_workspace(QUERY)
    assert next(row for row in full.sources if row.id == DIRECT).connection == "mixed"
    assert (
        next(row for row in full.sources if row.id == "fictional-empty").connection == "bluetooth"
    )
    assert set(full.options.connections) == {"tcp", "bluetooth"}
    assert full.statistics.receptions == full.statistics.logical_packets == 2
    for connection in ("tcp", "bluetooth"):
        selected = views.read_workspace(
            replace(QUERY, filters=WorkspaceFilters(source=DIRECT, connection=connection))
        )
        assert selected.statistics.receptions == selected.statistics.logical_packets == 1
        assert len(selected.sources) == 1 and selected.sources[0].connection == connection
        assert any(
            row.source_id == DIRECT and row.note == "Fictional observed coverage"
            for row in selected.coverage
        )
        assert {copy.connection for row in selected.traffic for copy in row.receptions} == {
            connection
        }
    absent = views.read_workspace(
        replace(QUERY, filters=WorkspaceFilters(source=DIRECT, connection="mqtt"))
    )
    assert absent.sources == absent.coverage == absent.traffic == ()


@pytest.mark.parametrize("kind", ["neighbor", "traceroute"])
@pytest.mark.parametrize("mqtt_first", [False, True])
def test_report_dedup_retains_exact_delivery_pairs_and_one_reported_sample(
    database: Database,
    kind: str,
    mqtt_first: bool,
) -> None:
    _network, _service, direct, broker = seed(database, mqtt=True)
    assert broker is not None
    evidence = "reported_neighbor" if kind == "neighbor" else "traceroute"
    data = observation(
        packet_type="neighborinfo" if kind == "neighbor" else "traceroute",
        port=71 if kind == "neighbor" else 70,
        node_claim=None,
        native_destination=LOCAL,
        neighbors=NeighborReport(PEER, (NeighborEntry(9, 5.5),)) if kind == "neighbor" else None,
        traceroute=RouteReport((9,), (4, 6), request_id=77) if kind == "traceroute" else None,
    )
    copies = [
        (direct, data),
        (broker, replace(data, connection="mqtt", decode_state="decoded_by_gateway")),
    ]
    if mqtt_first:
        copies.reverse()
    for index, (source, copy) in enumerate(copies):
        append(database, source, replace(copy, received_at=NOW + timedelta(seconds=index)))
    project(database)
    views = PostgresObservationRepository(database)
    full = views.read_workspace(QUERY)
    assert full.statistics.logical_packets == 1 and full.statistics.receptions == 2
    expected_links = [row for row in full.links if row.evidence == evidence]
    assert len(expected_links) == (1 if kind == "neighbor" else 2)
    assert all(row.sample_count == 1 for row in expected_links)
    with database.session() as session:
        records = [row for row in read_ingestion(session, QUERY).links if row.evidence == evidence]
        assert all(set(row.delivery_pairs) == {(DIRECT, "tcp"), (MQTT, "mqtt")} for row in records)
    matching_pairs: tuple[tuple[str, ConnectionType], ...] = ((DIRECT, "tcp"), (MQTT, "mqtt"))
    for source, connection in matching_pairs:
        selected = views.read_workspace(
            replace(
                QUERY,
                filters=WorkspaceFilters(source=source, connection=connection, evidence=evidence),
            )
        )
        assert {row.id for row in selected.links} == {row.id for row in expected_links}
        assert selected.statistics.sources == 1
        filtered_connection = views.read_workspace(
            replace(QUERY, filters=WorkspaceFilters(connection=connection, evidence=evidence))
        )
        assert filtered_connection.statistics.sources == 1
    contradictory_pairs: tuple[tuple[str, ConnectionType], ...] = ((DIRECT, "mqtt"), (MQTT, "tcp"))
    for source, connection in contradictory_pairs:
        impossible = views.read_workspace(
            replace(
                QUERY,
                filters=WorkspaceFilters(source=source, connection=connection, evidence=evidence),
            )
        )
        assert impossible.links == () and impossible.statistics.link_samples == 0


def test_local_reports_refresh_metadata_and_reported_neighbors_without_rf_reception(
    database: Database,
) -> None:
    network, _service, direct, _ = seed(database)
    base = observation(
        native_sender=LOCAL,
        node_claim=NodeClaim(LOCAL, "Cached local name"),
        ingest_class="device_cache",
        telemetry=(TelemetryValue("battery", 100, "%"),),
    )
    append(database, direct, base)
    for index, battery in enumerate((90, 10), 1):
        append(
            database,
            direct,
            replace(
                base,
                received_at=NOW + timedelta(seconds=index),
                packet_id=100 + index,
                ingest_class="local_report",
                node_claim=NodeClaim(LOCAL, "Current local name"),
                telemetry=(TelemetryValue("battery", battery, "%"),),
            ),
            delayed=index == 2,
        )
    append(
        database,
        direct,
        replace(
            base,
            received_at=NOW + timedelta(seconds=3),
            packet_id=104,
            ingest_class="local_report",
            node_claim=None,
            telemetry=(),
            packet_type="neighborinfo",
            port=71,
            neighbors=NeighborReport(LOCAL, (NeighborEntry(PEER, 5.5),)),
        ),
    )
    append(
        database,
        direct,
        replace(
            base,
            received_at=NOW + timedelta(seconds=4),
            packet_id=105,
            ingest_class="local_report",
            node_claim=None,
            telemetry=(),
            packet_type="position",
            port=3,
            position=PositionSample(45, 11, precision_bits=32, origin="local_report"),
        ),
    )
    project(database)
    views = PostgresObservationRepository(database)
    result = views.read_workspace(QUERY)
    assert result.statistics.logical_packets == result.statistics.receptions == 0
    assert result.statistics.excluded_observations == 5
    assert all(row.last_heard is None for row in result.nodes)
    assert {row.evidence for row in result.links} == {"reported_neighbor"}
    assert result.links[0].sample_count == 1 and result.links[0].snr_db == 5.5
    local_id = mesh_node_id(network, LOCAL)
    local_node = next(row for row in result.nodes if row.id == local_id)
    assert local_node.name == "Current local name"
    assert local_node.position is not None and local_node.position.origin == "local_report"
    metadata = PostgresSourceRepository(database).node_data(local_id)
    assert metadata.telemetry[0].value == 10
    assert (
        metadata.telemetry[0].ingest_class == "local_report"
        and not metadata.telemetry[0].age_unknown
    )
    assert metadata.telemetry[0].received_at == NOW + timedelta(seconds=2)
    with database.session() as session:
        reports = list(
            session.scalars(
                select(IngestionReceiptRow).where(
                    IngestionReceiptRow.ingest_class == "local_report"
                )
            )
        )
        assert len(reports) == 4
        assert all(
            row.admitted_payload["rssi_dbm"] is None and row.admitted_payload["snr_db"] is None
            for row in reports
        )
    local_copies = [
        copy
        for row in result.traffic
        for copy in row.receptions
        if copy.ingest_class == "local_report"
    ]
    assert all(
        not copy.counts_as_traffic and copy.evidence == "local_report" and copy.snr_db is None
        for copy in local_copies
    )


def test_the_list_of_a_radio_gives_lines_with_the_time_of_each_reception(
    database: Database,
) -> None:
    network, _service, direct, _ = seed(database)
    heard_at = NOW - timedelta(minutes=40)
    append(
        database,
        direct,
        observation(
            native_sender=LOCAL,
            packet_id=0,
            ingest_class="local_report",
            packet_type="neighborinfo",
            port=71,
            node_claim=None,
            neighbors=NeighborReport(LOCAL, (NeighborEntry(PEER, 5.5, heard_at),)),
        ),
    )
    project(database)
    result = PostgresObservationRepository(database).read_workspace(QUERY)
    assert result.statistics.receptions == 0
    (link,) = result.links
    assert (link.transmitter, link.receiver) == (
        mesh_node_id(network, PEER),
        mesh_node_id(network, LOCAL),
    )
    assert link.evidence == "reported_neighbor" and link.snr_db == 5.5
    assert link.observed_at == heard_at


def test_local_report_and_mqtt_copy_share_one_report_without_fabricating_local_rf(
    database: Database,
) -> None:
    _network, _service, direct, broker = seed(database, mqtt=True)
    assert broker is not None
    report = observation(
        native_sender=LOCAL,
        ingest_class="local_report",
        packet_type="neighborinfo",
        port=71,
        node_claim=None,
        neighbors=NeighborReport(LOCAL, (NeighborEntry(PEER, 5.5),)),
    )
    append(database, direct, report)
    append(
        database,
        broker,
        replace(
            report,
            received_at=NOW + timedelta(seconds=1),
            connection="mqtt",
            ingest_class="live",
            decode_state="decoded_by_gateway",
            gateway_id=0x11111111,
        ),
    )
    project(database)
    result = PostgresObservationRepository(database).read_workspace(QUERY)
    assert result.statistics.logical_packets == result.statistics.receptions == 1
    assert result.statistics.excluded_observations == 1
    neighbors = [row for row in result.links if row.evidence == "reported_neighbor"]
    assert len(neighbors) == 1 and neighbors[0].sample_count == 1
    assert all(row.evidence != "local_reception" for row in result.links)


def test_link_codec_preserves_pairs_and_legacy_single_connection_snapshots() -> None:
    old = LinkRecord(
        "link",
        "peer",
        "local",
        "local",
        DIRECT,
        "reported_neighbor",
        5,
        NOW,
        "Fictional",
        "tcp",
        (DIRECT, "other"),
    )
    encoded = encode_replay(ReplayBatch(links=(old,)))
    del encoded["links"][0]["delivery_pairs"]
    legacy = decode_replay(encoded).links[0]
    assert legacy.deliveries == ((DIRECT, "tcp"), ("other", "tcp"))
    current = replace(old, delivery_pairs=((DIRECT, "tcp"), ("other", "bluetooth")))
    assert decode_replay(encode_replay(ReplayBatch(links=(current,)))).links == (current,)
    local = observation(ingest_class="local_report")
    sanitized = decode_observation(encode_observation(local))
    assert sanitized.ingest_class == "local_report"
    assert sanitized.rssi_dbm is sanitized.snr_db is None
