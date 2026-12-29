"""Boundary cases for evidence selection and bounded domain output."""

from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.observations import Node, Protocol
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    REFERENCE_TIME,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.domain.workspace_query import build_workspace, freshness
from bunnyui_fixture import fixture_batch
from bunnyui_fixture.scale import scale_batch


def test_reception_position_and_node_limits_are_explicit() -> None:
    batch = scale_batch(node_count=5001, packet_count=201)
    assert batch.replay is not None
    result = build_workspace(
        "fixture:1", batch.nodes, batch.sources, batch.replay, WorkspaceQuery()
    )
    assert result.statistics.nodes == 5001
    assert result.bounds.nodes_truncated and result.bounds.links_truncated
    assert result.bounds.total_nodes == 5001 and result.bounds.total_links == 10002
    assert len(result.nodes) == 5000 and len(result.links) < 10002
    ids = {node.id for node in result.nodes}
    assert all({link.transmitter, link.receiver, link.reporter} <= ids for link in result.links)
    assert result.bounds.total_traffic == 201 and result.bounds.traffic_truncated


def test_copy_and_position_history_limits_keep_authoritative_counters() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    replay = batch.replay
    packet = replay.packets[0]
    copies = tuple(
        replace(
            replay.receptions[0],
            id=f"copy-{index}",
            packet=packet.id,
            received_at=REFERENCE_TIME - timedelta(minutes=1, seconds=index),
        )
        for index in range(25)
    )
    positions = tuple(
        replace(
            replay.positions[0],
            id=f"position-{index}",
            observed_at=REFERENCE_TIME - timedelta(minutes=index + 1),
        )
        for index in range(40)
    )
    replay = replace(replay, packets=(packet,), receptions=copies, positions=positions)
    result = build_workspace("fixture:1", batch.nodes, batch.sources, replay, WorkspaceQuery())
    assert result.statistics.logical_packets == 1 and result.statistics.receptions == 25
    traffic = result.traffic[0]
    assert traffic.reception_count == 25 and traffic.receptions_truncated
    assert len(traffic.receptions) == 20
    base = next(node for node in result.nodes if node.id == "fixture-base")
    assert len(base.position_history) == 32


def test_network_filter_does_not_select_another_network_link_via_reporter() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    first, second = "different-a", "different-b"
    extras = tuple(
        Node(id, id, Protocol.MESHTASTIC, "different-network", batch.sources[0].id)
        for id in (first, second)
    )
    replay = replace(
        batch.replay,
        links=(
            replace(
                batch.replay.links[0], transmitter=first, receiver=second, reporter="fixture-base"
            ),
        ),
    )
    result = build_workspace(
        "fixture:1",
        (*batch.nodes, *extras),
        batch.sources,
        replay,
        WorkspaceQuery(WorkspaceFilters(network="fixture-meshtastic")),
    )
    assert result.links == ()


def test_freshness_boundaries_match_evidence_contract() -> None:
    for seconds in (7200, 46800, 86400):
        assert (
            freshness(REFERENCE_TIME - timedelta(seconds=seconds), REFERENCE_TIME, seconds)
            == "fresh"
        )
        assert (
            freshness(REFERENCE_TIME - timedelta(seconds=seconds + 1), REFERENCE_TIME, seconds)
            == "stale"
        )
    assert freshness(None, REFERENCE_TIME, 7200) == "unknown"


@pytest.mark.parametrize(
    "period",
    [
        TimeRange(DEFAULT_RANGE.until, DEFAULT_RANGE.since),
        TimeRange(DEFAULT_RANGE.since, DEFAULT_RANGE.since),
        TimeRange(DEFAULT_RANGE.since, DEFAULT_RANGE.since + timedelta(days=32)),
        TimeRange(DEFAULT_RANGE.since.replace(tzinfo=None), DEFAULT_RANGE.until),
    ],
)
def test_invalid_time_query_fails_before_repository(period: TimeRange) -> None:
    with pytest.raises(ValueError):
        WorkspaceQuery(range=period)


def test_omitted_context_endpoints_count_toward_node_truncation() -> None:
    batch = scale_batch(node_count=5001, packet_count=1)
    assert batch.replay is not None
    center = batch.nodes[0].id
    links = tuple(
        replace(
            batch.replay.links[0],
            id=f"fanout-{index}",
            transmitter=center,
            receiver=node.id,
            reporter=node.id,
        )
        for index, node in enumerate(batch.nodes[1:])
    )
    result = build_workspace(
        "fixture:1",
        batch.nodes,
        batch.sources,
        replace(batch.replay, links=links),
        WorkspaceQuery(WorkspaceFilters(node=center)),
    )
    assert result.statistics.nodes == 1
    assert result.bounds.total_nodes == 5001 and result.bounds.nodes_truncated
    assert result.bounds.total_links == 5000 and result.bounds.links_truncated
    assert len(result.nodes) == 5000 and len(result.links) == 4999


def test_microsecond_range_has_positive_half_open_timeline_buckets() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    at = batch.replay.receptions[0].received_at
    for duration in (1, 49, 100):
        period = TimeRange(at, at + timedelta(microseconds=duration))
        result = build_workspace(
            "fixture:1", batch.nodes, batch.sources, batch.replay, WorkspaceQuery(range=period)
        )
        assert result.statistics.logical_packets == result.statistics.receptions == 1
        assert sum(bucket.logical_packets for bucket in result.timeline) == 1
        assert all(bucket.since < bucket.until for bucket in result.timeline)
        assert result.timeline[0].since == period.since
        assert result.timeline[-1].until == period.until
        assert all(
            left.until == right.since
            for left, right in zip(result.timeline, result.timeline[1:], strict=False)
        )


def test_logical_timeline_counts_first_reception_once_across_bucket_boundary() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    packet = batch.replay.packets[0]
    copies = tuple(
        replace(
            batch.replay.receptions[0],
            id=f"boundary-{index}",
            packet=packet.id,
            received_at=REFERENCE_TIME - timedelta(minutes=minutes),
        )
        for index, minutes in enumerate((61, 59))
    )
    result = build_workspace(
        "fixture:1",
        batch.nodes,
        batch.sources,
        replace(batch.replay, packets=(packet,), receptions=copies),
        WorkspaceQuery(),
    )
    populated = [bucket for bucket in result.timeline if bucket.receptions]
    assert len(populated) == 2
    assert [(bucket.logical_packets, bucket.receptions) for bucket in populated] == [(1, 1), (0, 1)]
    assert result.statistics.logical_packets == 1


def test_excluded_copy_burst_cannot_evict_counted_detail_rows() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    packet = batch.replay.packets[0]
    counted = tuple(
        copy
        for copy in batch.replay.receptions
        if copy.packet == packet.id and copy.counts_as_traffic
    )
    excluded = tuple(
        replace(
            counted[0],
            id=f"excluded-{index}",
            counts_as_traffic=False,
            ingest_class="cache" if index % 2 else "retained",
            received_at=REFERENCE_TIME - timedelta(seconds=index + 1),
        )
        for index in range(25)
    )
    replay = replace(batch.replay, packets=(packet,), receptions=(*counted, *excluded))
    result = build_workspace("fixture:1", batch.nodes, batch.sources, replay, WorkspaceQuery())
    row = result.traffic[0]
    assert (row.reception_count, row.observation_count, row.excluded_observation_count) == (
        2,
        27,
        25,
    )
    assert row.received_at == max(copy.received_at for copy in counted)
    assert len(row.receptions) == 20 and row.receptions_truncated
    assert [copy.id for copy in row.receptions[:2]] == [copy.id for copy in reversed(counted)]
    assert sum(copy.counts_as_traffic for copy in row.receptions) == 2
    assert result.statistics.receptions == 2 and result.statistics.excluded_observations == 25
