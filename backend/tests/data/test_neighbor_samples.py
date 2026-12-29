"""Neighbor report age limits and the difference between a report and a sample."""

from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.workspace import (
    MQTT_HOP,
    REFERENCE_TIME,
    LinkRecord,
    ReplayBatch,
    TimeRange,
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.domain.workspace_query import build_workspace
from bunnyui_fixture import fixture_batch

PERIOD = TimeRange(REFERENCE_TIME - timedelta(days=5), REFERENCE_TIME)
START = REFERENCE_TIME - timedelta(days=1)
REPORT = LinkRecord(
    "report",
    "fixture-ridge",
    "fixture-base",
    "fixture-base",
    "fixture-meshtastic-radio",
    "reported_neighbor",
    5.5,
    START,
    "synthetic Neighbor Info report",
    "serial",
)


def build(*links: LinkRecord) -> Workspace:
    batch = fixture_batch()
    return build_workspace(
        "fixture:1",
        batch.nodes,
        batch.sources,
        ReplayBatch(links=links),
        WorkspaceQuery(range=PERIOD),
    )


def later(
    elapsed: timedelta, snr: float | None = 5.5, *, interval: int | None = None
) -> LinkRecord:
    return replace(
        REPORT,
        id=f"report-{elapsed.total_seconds():.0f}",
        observed_at=START + elapsed,
        snr_db=snr,
        report_interval_seconds=interval,
    )


@pytest.mark.parametrize("interval,hours", [(14400, 9), (86400, 49), (None, 13), (0, 13)])
def test_neighbor_age_limit_follows_the_declared_interval(interval: int | None, hours: int) -> None:
    at_limit = replace(
        REPORT,
        observed_at=REFERENCE_TIME - timedelta(hours=hours),
        report_interval_seconds=interval,
    )
    link = build(at_limit).links[0]
    assert link.freshness == "fresh" and link.freshness_seconds == hours * 3600
    expired = replace(at_limit, observed_at=at_limit.observed_at - timedelta(seconds=1))
    assert build(expired).links[0].freshness == "stale"


def test_newest_report_sets_the_age_limit_when_the_interval_changes() -> None:
    link = build(
        later(timedelta(), 4, interval=86400), later(timedelta(hours=1), 6, interval=14400)
    ).links[0]
    assert link.freshness_seconds == 9 * 3600 and link.freshness == "stale"


def test_cached_repeats_refresh_the_link_and_the_horizon_does_not_slide() -> None:
    result = build(*(later(timedelta(hours=hours), interval=21600) for hours in (0, 6, 12, 18)))
    link = result.links[0]
    # Two 6-hour intervals end at 12 hours, so the report at 18 hours needs a new reception.
    assert (link.sample_count, link.known_signal_samples) == (2, 2)
    assert link.possibly_cached_repeats == 2 and result.statistics.link_samples == 2
    assert link.observed_at == START + timedelta(hours=18) and link.snr_db == 5.5


def test_cached_repeats_do_not_weight_the_mean() -> None:
    link = build(
        *(later(timedelta(hours=hours), 4, interval=14400) for hours in (0, 2, 4)),
        later(timedelta(hours=6), 8, interval=14400),
    ).links[0]
    assert (link.sample_count, link.possibly_cached_repeats, link.snr_db) == (2, 2, 6)


def test_changed_signal_is_independent_even_when_a_value_returns() -> None:
    link = build(
        later(timedelta(), 5), later(timedelta(hours=1), 8), later(timedelta(hours=2), 5)
    ).links[0]
    assert (link.sample_count, link.possibly_cached_repeats, link.snr_db) == (3, 0, 6)


@pytest.mark.parametrize("extra_seconds,expected", [(0, (1, 1)), (1, (2, 0))])
def test_unknown_interval_uses_the_twelve_hour_cache_horizon(
    extra_seconds: int, expected: tuple[int, int]
) -> None:
    link = build(later(timedelta()), later(timedelta(hours=12, seconds=extra_seconds))).links[0]
    assert (link.sample_count, link.possibly_cached_repeats) == expected


def test_unknown_signal_is_never_called_a_cached_repeat() -> None:
    link = build(later(timedelta(), None), later(timedelta(hours=1), None)).links[0]
    assert (link.sample_count, link.known_signal_samples) == (2, 0)
    assert link.possibly_cached_repeats == 0 and link.snr_db is None


def test_other_directions_and_receptions_are_not_repeats() -> None:
    opposite = replace(
        later(timedelta(hours=1)),
        transmitter="fixture-base",
        receiver="fixture-ridge",
        reporter="fixture-ridge",
    )
    receptions = tuple(
        replace(REPORT, id=f"reception-{index}", evidence="local_reception") for index in range(2)
    )
    result = build(REPORT, opposite, *receptions)
    assert result.statistics.link_samples == 4
    assert all(link.possibly_cached_repeats == 0 for link in result.links)
    heard = next(link for link in result.links if link.evidence == "local_reception")
    assert heard.sample_count == 2


def test_repeat_through_another_source_is_not_another_independent_sample() -> None:
    repeat = replace(later(timedelta(hours=1)), source_id="fixture-mqtt", connection="mqtt")
    result = build(REPORT, repeat)
    assert [link.sample_count for link in result.links] == [1, 1]
    assert result.statistics.link_samples == 1


def test_evidence_filter_rejects_excluded_copies_with_an_authored_reception_label() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    replay = batch.replay
    excluded = [row for row in replay.receptions if not row.counts_as_traffic]
    assert {row.evidence for row in excluded} == {"gateway_reported_reception", "local_reception"}

    def selected(filters: WorkspaceFilters) -> Workspace:
        return build_workspace(
            "fixture:1", batch.nodes, batch.sources, replay, WorkspaceQuery(filters)
        )

    assert selected(WorkspaceFilters()).statistics.excluded_observations == 3
    assert selected(WorkspaceFilters(evidence="gateway_reported_reception")).traffic == ()
    heard = selected(WorkspaceFilters(evidence="local_reception"))
    assert (heard.statistics.logical_packets, heard.statistics.receptions) == (5, 6)
    assert heard.statistics.excluded_observations == 0


def test_a_hop_over_mqtt_is_listed_and_is_no_sample() -> None:
    recent = REFERENCE_TIME - timedelta(hours=1)
    hop = replace(REPORT, id="hop", evidence=MQTT_HOP, snr_db=None, observed_at=recent)
    result = build(REPORT, hop)
    assert {link.evidence for link in result.links} == {"reported_neighbor", MQTT_HOP}
    assert result.statistics.link_samples == 1
    listed = next(link for link in result.links if link.evidence == MQTT_HOP)
    assert (listed.sample_count, listed.snr_db, listed.freshness_seconds) == (1, None, 86400)
    # It keeps the age limit of a traced route.
    old = replace(hop, observed_at=REFERENCE_TIME - timedelta(hours=25))
    assert build(old).links[0].freshness == "stale"
