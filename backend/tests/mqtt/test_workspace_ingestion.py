"""Actual PostgreSQL workspace integration with projected MQTT evidence."""

from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import NeighborEntry, NeighborReport, PositionSample
from bunnyui.domain.positions import OverrideRemoval
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    REFERENCE_TIME,
    PositionRecord,
    ReplayBatch,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.storage import observations as observation_storage
from bunnyui.storage import workspace as workspace_storage
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState, SourceProjection
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.replay import ReplayPosition, encode_replay, install_replay
from bunnyui.storage.source_tables import (
    PositionRemovalRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceHealthRow,
)
from bunnyui_fixture import fixture_batch

from backend.tests.mqtt.test_ingestion import NOW, QUERY, delivery, observation, seed

pytestmark = pytest.mark.integration


def project_pending(database: Database) -> None:
    with Projector(database) as projector:
        assert projector.run_once() >= 1


def test_projector_checkpoint_exposes_real_ingestion_without_fixture_clock(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    repository = seed(database)
    views = PostgresObservationRepository(database)
    before = views.read_workspace(WorkspaceQuery(use_default_range=True))
    repository.append(delivery("live", observation(NOW - timedelta(minutes=1))))
    assert views.read_workspace(WorkspaceQuery(use_default_range=True)).cursor == before.cursor
    assert not views.read_workspace(WorkspaceQuery(use_default_range=True)).traffic
    project_pending(database)
    after = views.read_workspace(WorkspaceQuery(use_default_range=True))
    assert after.cursor != before.cursor and not after.fixture
    assert after.range == TimeRange(NOW - timedelta(days=1), NOW)
    assert after.reference_time == NOW and after.default_range == after.range
    assert after.statistics.logical_packets == after.statistics.receptions == 1
    assert all("Synthetic replay" not in limitation for limitation in after.limitations)


def test_empty_configured_network_is_valid_but_unknown_network_is_rejected(
    database: Database,
) -> None:
    from bunnyui.domain.workspace import InvalidWorkspaceFilter

    seed(database)
    views = PostgresObservationRepository(database)
    empty = views.read_workspace(WorkspaceQuery(WorkspaceFilters(network="other-network")))
    assert empty.statistics.nodes == empty.statistics.logical_packets == 0
    assert "other-network" in empty.options.networks
    with pytest.raises(InvalidWorkspaceFilter):
        views.read_workspace(WorkspaceQuery(WorkspaceFilters(network="typo-network")))


def test_neighbor_sample_counts_once_and_can_be_filtered_by_either_carrying_source(
    database: Database,
) -> None:
    repository = seed(database, second_source=True)
    data = replace(
        observation(),
        packet_type="neighborinfo",
        port=71,
        neighbors=NeighborReport(0x12345678, (NeighborEntry(9, 7.5),)),
    )
    repository.append(delivery("first", data))
    repository.append(
        delivery(
            "second", replace(data, received_at=NOW + timedelta(seconds=1)), source="second-source"
        )
    )
    project_pending(database)
    views = PostgresObservationRepository(database)
    full = views.read_workspace(
        replace(QUERY, filters=WorkspaceFilters(evidence="reported_neighbor"))
    )
    assert full.statistics.link_samples == 1 and full.statistics.sources == 2
    for source in ("fictional-source", "second-source"):
        result = views.read_workspace(
            replace(QUERY, filters=WorkspaceFilters(source=source, evidence="reported_neighbor"))
        )
        assert result.statistics.link_samples == 1 and result.statistics.sources == 1
        assert len(result.links) == 1 and result.links[0].id == full.links[0].id


def test_a_radio_is_found_by_the_id_that_people_see(database: Database) -> None:
    repository = seed(database)
    repository.append(delivery("live", observation()))
    project_pending(database)
    views = PostgresObservationRepository(database)
    listed = views.read_workspace(QUERY).nodes
    shown = next(node for node in listed if node.native_id == "!12345678")
    for search in ("!12345678", "!1234", "45678", "!12345678".upper()):
        found = views.read_workspace(replace(QUERY, filters=WorkspaceFilters(search=search)))
        assert shown.id in {node.id for node in found.nodes if not node.context_only}
    missing = views.read_workspace(replace(QUERY, filters=WorkspaceFilters(search="!12345679")))
    assert missing.statistics.nodes == 0
    catalog = {node.id: node.native_id for node in views.read_snapshot().nodes}
    assert catalog[shown.id] == "!12345678"


def test_unknown_sender_counts_without_fabricating_a_node_and_node_filters_exclude_it(
    database: Database,
) -> None:
    repository = seed(database)
    repository.append(
        delivery(
            "unknown",
            replace(observation(), native_sender=None, native_destination=None, gateway_id=None),
        )
    )
    project_pending(database)
    views = PostgresObservationRepository(database)
    result = views.read_workspace(QUERY)
    assert result.statistics.nodes == 0 and result.nodes == ()
    assert result.statistics.logical_packets == result.statistics.receptions == 1
    assert (
        views.read_workspace(
            replace(QUERY, filters=WorkspaceFilters(watched=False))
        ).statistics.logical_packets
        == 0
    )
    assert (
        views.read_workspace(
            replace(QUERY, filters=WorkspaceFilters(search="Unknown"))
        ).statistics.logical_packets
        == 0
    )


def test_effective_fine_position_latest_coarse_age_and_override_removal_are_durable(
    database: Database,
) -> None:
    repository = seed(database)
    fine = replace(
        observation(NOW - timedelta(hours=3)), position=PositionSample(10.0000001, 20.0000001, 32)
    )
    public = replace(
        observation(NOW - timedelta(minutes=10)),
        packet_id=43,
        packet_type="map_report",
        is_map_report=True,
        ingest_class="map_report",
        position=PositionSample(9.99424, 19.9950336, 15, origin="map_report"),
    )
    repository.append(delivery("fine", fine))
    repository.append(delivery("coarse", public))
    project_pending(database)
    views = PostgresObservationRepository(database)
    query = WorkspaceQuery(range=TimeRange(NOW - timedelta(days=1), NOW))
    node_id = mesh_node_id("fictional-network", 0x12345678)
    node = next(row for row in views.read_workspace(query).nodes if row.id == node_id)
    assert node.position is not None and node.latest_position_report is not None
    assert node.position.longitude == fine.position.longitude if fine.position else False
    assert node.position.freshness == "stale" and node.position.precision_bits == 32
    assert node.latest_position_report.precision_bits == 15
    assert node.latest_position_report.observed_at == public.received_at
    assert node.position_selection_reason == "retained_finer"
    manual = PositionRecord(
        "manual-position",
        node_id,
        99,
        40,
        None,
        NOW - timedelta(minutes=5),
        "operator_override",
        received_at=NOW - timedelta(minutes=5),
    )
    with database.session() as session:
        session.add(
            ReplayPosition(
                id=manual.id,
                node=node_id,
                observed_at=manual.observed_at,
                payload=encode_replay(ReplayBatch(positions=(manual,)))["positions"][0],
            )
        )
        removal = OverrideRemoval("manual-removal", node_id, NOW - timedelta(minutes=1))
        session.add(
            PositionRemovalRow(id=removal.id, node_id=node_id, occurred_at=removal.observed_at)
        )
    historical = views.read_workspace(
        replace(query, range=TimeRange(query.range.since, NOW - timedelta(minutes=1)))
    )
    prior = next(row for row in historical.nodes if row.id == node_id)
    assert prior.position is not None and prior.position.longitude == 99
    current = next(row for row in views.read_workspace(query).nodes if row.id == node_id)
    assert current.position is not None and current.position.longitude == 20.0000001
    assert current.position_selection_reason == "retained_finer"
    assert any(row.origin == "operator_override" for row in current.position_history)


def test_retained_fallback_position_exposes_unknown_age_and_does_not_replace_live(
    database: Database,
) -> None:
    repository = seed(database)
    retained = replace(
        observation(NOW - timedelta(minutes=1)),
        ingest_class="retained",
        position=PositionSample(10, 20, 32),
    )
    repository.append(delivery("retained", retained))
    project_pending(database)
    views = PostgresObservationRepository(database)
    node_id = mesh_node_id("fictional-network", 0x12345678)
    node = next(row for row in views.read_workspace(QUERY).nodes if row.id == node_id)
    assert node.position is not None and node.position.freshness == "unknown"
    normal = replace(
        observation(NOW - timedelta(hours=1)), packet_id=43, position=PositionSample(11, 21, 32)
    )
    repository.append(delivery("normal", normal))
    project_pending(database)
    node = next(row for row in views.read_workspace(QUERY).nodes if row.id == node_id)
    assert node.position is not None and node.position.longitude == 21


@pytest.mark.parametrize("state", ["connected", "subscribed", "limited"])
@pytest.mark.parametrize("generation,age_seconds", [(6, 30), (7, 300), (7, 30)])
def test_coverage_uses_only_recorded_intervals_and_health_freshness_is_fenced(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    generation: int,
    age_seconds: int,
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    repository = seed(database)
    repository.append(delivery("packet", observation(NOW - timedelta(minutes=1))))
    project_pending(database)
    with database.session() as session:
        source = session.get(SourceProjection, "fictional-source")
        assert source is not None
        source.state = state
        session.add(
            SourceCoverageRow(
                id=str(uuid4()),
                source_id="fictional-source",
                since=NOW - timedelta(hours=3),
                until=NOW - timedelta(hours=2),
                state="connected",
                note="Fictional connected interval",
            )
        )
        session.add(
            SourceCoverageRow(
                id=str(uuid4()),
                source_id="fictional-source",
                since=NOW - timedelta(hours=2),
                until=NOW - timedelta(hours=1),
                state="gap",
                note="Fictional outage interval",
            )
        )
        session.add(
            SourceHealthRow(
                id="fictional-source",
                generation=generation,
                payload={"state": state},
                occurred_at=NOW - timedelta(seconds=age_seconds),
            )
        )
    result = PostgresObservationRepository(database).read_workspace(
        WorkspaceQuery(range=TimeRange(NOW - timedelta(hours=4), NOW))
    )
    assert result.sources[0].state == (
        state if generation == 7 and age_seconds <= 90 else "unknown"
    )
    assert [row.state for row in result.coverage] == ["unknown", "connected", "gap", "unknown"]
    assert result.coverage[1].until == NOW - timedelta(hours=2)
    assert result.coverage[-1].since == NOW - timedelta(hours=1)


def test_disabled_configuration_is_not_replaced_by_stale_health(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(workspace_storage, "utc_now", lambda: NOW)
    repository = seed(database)
    repository.append(delivery("packet", observation(NOW - timedelta(minutes=1))))
    project_pending(database)
    with database.session() as session:
        config = session.get(SourceConfigurationRow, "fictional-source")
        assert config is not None
        config.settings = {**config.settings, "enabled": False}
        session.add(
            SourceHealthRow(
                id="fictional-source",
                generation=6,
                payload={"state": "limited"},
                occurred_at=NOW - timedelta(minutes=5),
            )
        )
    assert PostgresObservationRepository(database).read_workspace(QUERY).sources[0].state == (
        "disabled"
    )


@pytest.mark.parametrize(
    "generation,age_seconds,enabled,expected",
    [
        (7, 30, True, "subscribed"),
        (7, 91, True, "unknown"),
        (6, 30, True, "unknown"),
        (None, 0, True, "unknown"),
        (7, 30, False, "disabled"),
    ],
)
def test_snapshot_and_workspace_agree_when_a_collector_stops_reporting(
    database: Database,
    monkeypatch: pytest.MonkeyPatch,
    generation: int | None,
    age_seconds: int,
    enabled: bool,
    expected: str,
) -> None:
    for module in (workspace_storage, observation_storage):
        monkeypatch.setattr(module, "utc_now", lambda: NOW)
    repository = seed(database)
    repository.append(delivery("packet", observation(NOW - timedelta(minutes=1))))
    project_pending(database)
    with database.session() as session:
        source = session.get(SourceProjection, "fictional-source")
        config = session.get(SourceConfigurationRow, "fictional-source")
        assert source is not None and config is not None
        # The last projected state survives a crash, so alone it would look healthy.
        source.state = "subscribed"
        config.settings = {**config.settings, "enabled": enabled}
        if generation is not None:
            session.add(
                SourceHealthRow(
                    id="fictional-source",
                    generation=generation,
                    payload={"state": "subscribed"},
                    occurred_at=NOW - timedelta(seconds=age_seconds),
                )
            )
    views = PostgresObservationRepository(database)
    assert views.read_workspace(QUERY).sources[0].state == expected
    snapshot = views.read_snapshot()
    assert snapshot.sources[0].state == expected and snapshot.occurred_at == NOW


def test_live_workspace_never_loads_preclassified_fixture_traffic(database: Database) -> None:
    repository = seed(database)
    repository.append(delivery("live", observation()))
    project_pending(database)
    batch = fixture_batch()
    assert batch.replay is not None
    # Reuse valid native catalog/source IDs so this specifically checks storage selection.
    sender = mesh_node_id("fictional-network", 0x12345678)
    packet = replace(
        batch.replay.packets[0], id="not-live-fixture", sender=sender, destination=None
    )
    reception = replace(
        batch.replay.receptions[0],
        id="not-live-reception",
        packet=packet.id,
        source_id="fictional-source",
        receiver=sender,
        received_at=NOW,
    )
    with database.session() as session:
        install_replay(session, ReplayBatch(packets=(packet,), receptions=(reception,)))
    result = PostgresObservationRepository(database).read_workspace(QUERY)
    assert not result.fixture and result.statistics.logical_packets == 1
    assert all(row.id != "not-live-fixture" for row in result.traffic)


def test_fixture_mode_preserves_reference_and_default_window(database: Database) -> None:
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(fixture_batch(), "explicit-fixture")
    project_pending(database)
    result = repository.read_workspace(WorkspaceQuery(use_default_range=True))
    assert result.fixture and result.reference_time == REFERENCE_TIME
    assert result.range == result.default_range == DEFAULT_RANGE
    # A fixture has no configuration or heartbeat, so both reads keep its authored state.
    assert {row.state for row in result.sources} == {"simulated"}
    assert {row.state for row in repository.read_snapshot().sources} == {"simulated"}
    with database.session() as session:
        state = session.get(RuntimeState, 1)
        assert state is not None and state.fixture_mode
