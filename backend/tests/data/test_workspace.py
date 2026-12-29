"""Actual PostgreSQL workspace evidence, filtering, and replay acceptance."""

from collections import Counter
from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    REFERENCE_TIME,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.services.observations import ObservationService
from bunnyui.storage.database import Database
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui_fixture import fixture_batch
from sqlalchemy.engine import Engine

pytestmark = pytest.mark.integration


def seed(database: Database) -> tuple[ObservationService, PostgresObservationRepository]:
    repository = PostgresObservationRepository(database)
    receipt = repository.submit_fixture(fixture_batch(), "workspace-fixture")
    assert not receipt.duplicate
    service = ObservationService(repository)
    assert service.workspace(WorkspaceQuery()).nodes == ()
    with Projector(database) as projector:
        assert projector.run_once() == 1
    return service, repository


def test_replay_counts_evidence_origins_and_signal_denominators(database: Database) -> None:
    service, _ = seed(database)
    workspace = service.workspace(WorkspaceQuery())
    assert workspace.cursor == service.snapshot().cursor
    assert workspace.statistics.nodes == 3
    assert workspace.statistics.positioned_nodes == 2
    assert workspace.statistics.logical_packets == 5
    assert workspace.statistics.receptions == 6
    assert workspace.statistics.excluded_observations == 3
    assert sum(bucket.logical_packets for bucket in workspace.timeline) == 5
    assert sum(bucket.receptions for bucket in workspace.timeline) == 6
    assert sum(bucket.excluded_observations for bucket in workspace.timeline) == 3
    assert len(workspace.traffic) == 6
    packet = next(row for row in workspace.traffic if row.id == "fixture-packet-1")
    assert packet.reception_count == 2
    assert packet.observation_count == 4 and packet.excluded_observation_count == 2
    assert sum(row.counts_as_traffic for row in packet.receptions) == 2
    assert {row.snr_db for row in packet.receptions} == {0, 9, 25}
    assert next(row for row in packet.receptions if row.rssi_dbm == 0).snr_db == 0
    report = next(row for row in workspace.links if row.evidence == "reported_neighbor")
    assert (report.transmitter, report.receiver, report.reporter) == (
        "fixture-ridge",
        "fixture-base",
        "fixture-base",
    )
    assert (report.sample_count, report.known_signal_samples, report.snr_db) == (3, 2, -5)
    outer = next(row for row in workspace.links if row.evidence == "local_reception")
    assert outer.snr_db == 9
    assert all(row.transmitter != row.receiver for row in workspace.links)
    assert any(row.state == "gap" for row in workspace.coverage)
    # The legacy snapshot remains the foundation projection, not this aggregation.
    assert service.snapshot().links[0].snr_db == 7.5


def test_retained_only_source_does_not_refresh_live_counters_or_links(database: Database) -> None:
    service, _ = seed(database)
    workspace = service.workspace(WorkspaceQuery(WorkspaceFilters(source="fixture-mqtt")))
    assert workspace.statistics.logical_packets == workspace.statistics.receptions == 0
    assert workspace.statistics.excluded_observations == 1
    assert len(workspace.traffic) == 1
    assert not workspace.traffic[0].counts_as_traffic
    assert workspace.links == ()
    assert all(node.last_heard is None and node.freshness == "unknown" for node in workspace.nodes)
    assert workspace.options.sources == service.workspace(WorkspaceQuery()).options.sources


def test_filters_must_match_the_same_reception_and_half_open_time(database: Database) -> None:
    service, _ = seed(database)
    impossible = WorkspaceFilters(source="fixture-mqtt", connection="serial")
    assert service.workspace(WorkspaceQuery(impossible)).traffic == ()
    absent_evidence = WorkspaceFilters(source="fixture-mqtt", evidence="reported_neighbor")
    assert service.workspace(WorkspaceQuery(absent_evidence)).statistics.excluded_observations == 0
    from bunnyui.domain.workspace import TimeRange

    start = REFERENCE_TIME - timedelta(minutes=90)
    interval = TimeRange(start, start + timedelta(minutes=1))
    workspace = service.workspace(WorkspaceQuery(range=interval))
    assert [row.id for row in workspace.traffic] == ["fixture-packet-1"]
    assert workspace.statistics.receptions == 1
    assert workspace.traffic[0].receptions[0].received_at == start
    assert len(workspace.traffic[0].receptions) == 1


def test_historical_position_does_not_follow_telemetry_or_future_fix(database: Database) -> None:
    service, _ = seed(database)
    from bunnyui.domain.workspace import TimeRange

    interval = TimeRange(DEFAULT_RANGE.since, REFERENCE_TIME - timedelta(hours=2))
    workspace = service.workspace(WorkspaceQuery(range=interval))
    base = next(node for node in workspace.nodes if node.id == "fixture-base")
    assert base.position is not None
    assert (base.position.longitude, base.position.latitude) == (11.0, 45.0)
    assert base.position.freshness == "stale"
    assert base.position_history == ()
    repeater = next(node for node in workspace.nodes if node.id == "fixture-repeater")
    assert repeater.position is None
    current = service.workspace(WorkspaceQuery())
    base = next(node for node in current.nodes if node.id == "fixture-base")
    assert base.position is not None and base.position.longitude == 11.1
    assert len(base.position_history) == 1


def test_context_nodes_and_watch_projection_share_workspace_checkpoint(database: Database) -> None:
    service, repository = seed(database)
    filtered = service.workspace(WorkspaceQuery(WorkspaceFilters(node="fixture-ridge")))
    assert filtered.statistics.nodes == 1
    assert {node.id for node in filtered.nodes} == {"fixture-ridge", "fixture-base"}
    assert next(node for node in filtered.nodes if node.id == "fixture-base").context_only
    before = service.workspace(WorkspaceQuery())
    repository.append_watch("fixture-ridge", True, "workspace-watch")
    assert service.workspace(WorkspaceQuery()).cursor == before.cursor
    with Projector(database) as projector:
        projector.run_once()
    after = service.workspace(WorkspaceQuery(WorkspaceFilters(watched=True)))
    assert after.cursor != before.cursor
    assert after.statistics.nodes == 1
    assert next(node for node in after.nodes if not node.context_only).watched


def test_preclassified_packet_identity_ignores_native_zero_reuse_and_network(
    database: Database,
) -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    # Two native42 packets in different networks, one reused42, and two native0
    # packets remain five authored logical identities even when every reception is live.
    packets = tuple(
        replace(
            row,
            packet_id=42 if index < 3 else 0,
            network_id="other-network" if index == 1 else "fixture-meshtastic",
        )
        for index, row in enumerate(batch.replay.packets[:5])
    )
    receptions = tuple(
        replace(batch.replay.receptions[0], id=f"identity-{index}", packet=row.id)
        for index, row in enumerate(packets)
    )
    batch = replace(batch, replay=replace(batch.replay, packets=packets, receptions=receptions))
    repository = PostgresObservationRepository(database)
    repository.submit_fixture(batch, "identities")
    with Projector(database) as projector:
        projector.run_once()
    workspace = repository.read_workspace(WorkspaceQuery())
    assert workspace.statistics.logical_packets == workspace.statistics.receptions == 5
    assert sorted(row.packet_id for row in workspace.traffic if row.packet_id is not None) == [
        0,
        0,
        42,
        42,
        42,
    ]


def test_workspace_repeatable_read_cannot_mix_cursor_and_new_watch(
    database: Database,
    app_engine: Engine,
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, get_ident

    from sqlalchemy import event

    service, repository = seed(database)
    before = service.workspace(WorkspaceQuery())
    ready, done = Event(), Event()
    reader: list[int] = []

    def pause(
        _connection: object,
        _cursor: object,
        statement: str,
        _params: object,
        _context: object,
        _many: bool,
    ) -> None:
        if reader and get_ident() == reader[0] and "FROM runtime_state" in statement:
            ready.set()
            assert done.wait(5)

    def read():
        reader.append(get_ident())
        return service.workspace(WorkspaceQuery())

    event.listen(app_engine, "after_cursor_execute", pause)
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(read)
            assert ready.wait(5)
            repository.append_watch("fixture-ridge", True, "workspace-between-queries")
            with Projector(database) as projector:
                projector.run_once()
            done.set()
            captured = pending.result(5)
    finally:
        done.set()
        event.remove(app_engine, "after_cursor_execute", pause)
    assert captured.cursor == before.cursor
    assert not next(node.watched for node in captured.nodes if node.id == "fixture-ridge")
    assert next(
        node.watched
        for node in service.workspace(WorkspaceQuery()).nodes
        if node.id == "fixture-ridge"
    )


def test_scale_totals_precede_bounded_lists_and_filters(database: Database) -> None:
    import gc
    import json
    from dataclasses import asdict
    from time import perf_counter

    from bunnyui_fixture.scale import scale_batch

    repository = PostgresObservationRepository(database)
    repository.submit_fixture(scale_batch(), "explicit-scale-fixture")
    with Projector(database) as projector:
        projector.run_once()
    # FastAPI caches keep the application of every earlier test. Without this, the
    # collector scans millions of their objects during the read, and doubles its time.
    gc.collect()
    gc.freeze()
    try:
        start = perf_counter()
        workspace = repository.read_workspace(WorkspaceQuery())
        elapsed = perf_counter() - start
    finally:
        gc.unfreeze()
    assert (workspace.statistics.nodes, workspace.statistics.positioned_nodes) == (5000, 5000)
    assert (workspace.statistics.logical_packets, workspace.statistics.receptions) == (6000, 12000)
    assert workspace.statistics.link_samples == 10000
    assert len(workspace.nodes) == 5000 and len(workspace.links) == 10000
    assert len(workspace.traffic) == 200 and workspace.bounds.traffic_truncated
    assert not workspace.bounds.nodes_truncated and not workspace.bounds.links_truncated
    assert workspace.bounds.total_traffic == 6000
    assert sum(bucket.logical_packets for bucket in workspace.timeline) == 6000
    # Every packet counts here, not only those in the bounded list.
    replay = scale_batch().replay
    assert replay is not None
    sent = Counter(packet.sender for packet in replay.packets)
    most = sorted(sent.items(), key=lambda row: (-row[1], row[0]))[:3]
    assert [(row.sender, row.logical_packets) for row in workspace.top_senders] == most
    payload_bytes = len(json.dumps(asdict(workspace), default=str).encode())
    # This isolated fixture budget includes the repository read and aggregation.
    # It is a regression threshold, not a production latency guarantee.
    assert elapsed < 3
    assert payload_bytes <= 10 * 1024 * 1024
    print(f"workspace-scale query_seconds={elapsed:.3f} json_bytes={payload_bytes}")
    selected = repository.read_workspace(
        WorkspaceQuery(WorkspaceFilters(search="Synthetic Node 00001"))
    )
    assert selected.statistics.nodes == 1
    assert selected.statistics.logical_packets < workspace.statistics.logical_packets
    assert all(
        {link.transmitter, link.receiver, link.reporter} <= {node.id for node in selected.nodes}
        for link in selected.links
    )


def test_query_budget_fails_without_silent_partial_totals(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    from bunnyui.domain.workspace import TimeRange
    from bunnyui.storage import replay

    service, _ = seed(database)
    monkeypatch.setattr(replay, "MAX_QUERY_RECORDS", 3)
    with pytest.raises(RuntimeError, match="record budget"):
        service.workspace(WorkspaceQuery())
    start = REFERENCE_TIME - timedelta(minutes=90)
    result = service.workspace(WorkspaceQuery(range=TimeRange(start, start + timedelta(minutes=1))))
    assert result.statistics.logical_packets == result.statistics.receptions == 1


def test_aggregate_link_identity_survives_narrower_time_window(database: Database) -> None:
    from bunnyui.domain.workspace import TimeRange

    service, _ = seed(database)
    full = service.workspace(WorkspaceQuery())
    narrower = service.workspace(
        WorkspaceQuery(range=TimeRange(REFERENCE_TIME - timedelta(minutes=99), REFERENCE_TIME))
    )
    original = next(row for row in full.links if row.evidence == "reported_neighbor")
    remaining = next(row for row in narrower.links if row.evidence == "reported_neighbor")
    assert original.id == remaining.id
    assert original.sample_count == 3 and remaining.sample_count == 2
    assert original.snr_db == -5 and remaining.snr_db == -10
    assert original.id != next(row.id for row in full.links if row.evidence == "local_reception")


def test_evidence_only_filter_limits_associated_nodes(database: Database) -> None:
    service, _ = seed(database)
    result = service.workspace(WorkspaceQuery(WorkspaceFilters(evidence="traceroute")))
    assert result.statistics.nodes == 2
    assert {node.id for node in result.nodes} == {"fixture-base", "fixture-ridge"}
    assert all(link.evidence == "traceroute" for link in result.links)
    assert result.traffic == ()


def test_traffic_uses_counted_time_order_and_separate_observation_totals(
    database: Database,
) -> None:
    service, _ = seed(database)
    result = service.workspace(WorkspaceQuery())
    row = next(row for row in result.traffic if row.id == "fixture-packet-1")
    assert row.received_at == REFERENCE_TIME - timedelta(minutes=89)
    assert (row.reception_count, row.observation_count, row.excluded_observation_count) == (2, 4, 2)
    assert [copy.counts_as_traffic for copy in row.receptions] == [True, True, False, False]
    assert row.receptions[0].received_at < row.receptions[2].received_at
    assert result.traffic.index(row) > next(
        index for index, packet in enumerate(result.traffic) if packet.id == "fixture-packet-reused"
    )
    retained = service.workspace(WorkspaceQuery(WorkspaceFilters(source="fixture-mqtt"))).traffic[0]
    assert (
        retained.reception_count,
        retained.observation_count,
        retained.excluded_observation_count,
    ) == (0, 1, 1)
    assert retained.received_at == retained.receptions[0].received_at
