"""Version 1 summary dimensions, bucket boundaries, and additivity."""

from datetime import UTC, date, datetime, timedelta, timezone

import pytest
from bunnyui.domain.retention import ROLLUP_FINAL_DELAY
from bunnyui.domain.rollups import (
    FAMILIES,
    LATE_ADMISSION,
    MAX_OCCURRENCE,
    RSSI_BINS,
    SETTLE_GUARD,
    SNR_BINS,
    Bucket,
    Grain,
    RollupFamily,
    RollupSelection,
    SignalBins,
    UnsupportedRollupFilter,
    buckets_at,
    day_buckets,
)
from bunnyui.storage import ingestion, meshcore_ingestion

START = datetime(2026, 8, 3, tzinfo=UTC)


def select(
    family: RollupFamily, scope: str | None = None, *filters: tuple[str, str]
) -> RollupSelection:
    return RollupSelection(
        family, Grain.DAILY, START, START + timedelta(days=1), scope, tuple(filters)
    )


@pytest.mark.parametrize(
    ("family", "scope", "dimension"),
    [
        (RollupFamily.RECEPTIONS, None, "receiver"),
        (RollupFamily.RECEPTIONS, None, "packet_type"),
        (RollupFamily.SIGNAL, None, "connection"),
        (RollupFamily.SIGNAL, None, "protocol"),
        (RollupFamily.PACKETS, "all", "network_id"),
        (RollupFamily.PACKETS, "network", "packet_type"),
        (RollupFamily.PACKETS, "sender", "network_id"),
        (RollupFamily.PACKETS, "network_type", "source_id"),
        (RollupFamily.ACTIVE_NODES, "network", "source_id"),
        (RollupFamily.TELEMETRY, None, "source_id"),
        (RollupFamily.COVERAGE, None, "network_id"),
    ],
)
def test_a_filter_that_no_summary_stores_is_refused_by_name(
    family: RollupFamily, scope: str | None, dimension: str
) -> None:
    with pytest.raises(UnsupportedRollupFilter) as refused:
        select(family, scope, (dimension, "fictional"))
    assert (refused.value.family, refused.value.dimension) == (family, dimension)
    assert refused.value.code == "statistics_dimension_unavailable"


def test_distinct_families_require_one_of_their_fixed_scopes() -> None:
    for family in (RollupFamily.PACKETS, RollupFamily.ACTIVE_NODES):
        for scope in (None, "source"):
            with pytest.raises(UnsupportedRollupFilter):
                select(family, scope)
    with pytest.raises(UnsupportedRollupFilter):
        select(RollupFamily.RECEPTIONS, "all")
    assert set(FAMILIES[RollupFamily.PACKETS].scopes) == {
        "all",
        "network",
        "network_type",
        "sender",
    }
    assert set(FAMILIES[RollupFamily.ACTIVE_NODES].scopes) == {"all", "network"}


def test_only_distinct_counts_and_attributes_cannot_be_combined() -> None:
    uncombinable = {
        (family, measure.name)
        for family, definition in FAMILIES.items()
        for measure in definition.measures
        if measure.combination in {"distinct", "attribute"}
    }
    assert uncombinable == {
        (RollupFamily.PACKETS, "packets"),
        (RollupFamily.ACTIVE_NODES, "nodes"),
        (RollupFamily.TELEMETRY, "unit"),
    }
    packets = FAMILIES[RollupFamily.PACKETS].measures[0]
    assert not packets.additive
    assert FAMILIES[RollupFamily.RECEPTIONS].measures[0].additive


@pytest.mark.parametrize(
    ("since", "until"),
    [
        (START + timedelta(hours=1), START + timedelta(days=1)),
        (START, START + timedelta(hours=30)),
        (START, START),
        (START.replace(tzinfo=None), START),
        (START.astimezone(timezone(timedelta(hours=2))), START + timedelta(days=1)),
    ],
)
def test_a_range_must_cover_whole_utc_buckets(since: datetime, until: datetime) -> None:
    with pytest.raises((ValueError, TypeError)):
        RollupSelection(RollupFamily.RECEPTIONS, Grain.DAILY, since, until)


def test_a_day_has_24_hours_and_one_daily_bucket() -> None:
    buckets = day_buckets(date(2026, 8, 3))
    assert len(set(buckets)) == 25
    assert {bucket.start for bucket in buckets if bucket.grain is Grain.HOURLY} == {
        START + timedelta(hours=hour) for hour in range(24)
    }
    assert Bucket(START, Grain.DAILY) in buckets


def test_a_record_belongs_to_the_buckets_that_start_at_or_before_it() -> None:
    last = START + timedelta(days=1) - timedelta(microseconds=1)
    assert set(buckets_at(last)) == {
        Bucket(START + timedelta(hours=23), Grain.HOURLY),
        Bucket(START, Grain.DAILY),
    }
    assert set(buckets_at(START)) == {Bucket(START, Grain.HOURLY), Bucket(START, Grain.DAILY)}
    # No partition can store this day, so no summary depends on it.
    assert buckets_at(datetime(9999, 12, 31, 12, tzinfo=UTC)) == ()


@pytest.mark.parametrize("bins", [SNR_BINS, RSSI_BINS])
def test_bins_cover_every_value_once_and_include_their_lower_bound(bins: SignalBins) -> None:
    assert bins.index(bins.lower - 0.25) == 0
    assert bins.index(bins.lower) == 1
    assert bins.index(bins.lower + bins.width - 0.25) == 1
    assert bins.index(bins.lower + bins.width) == 2
    assert bins.index(bins.upper - 0.25) == bins.interior
    assert bins.index(bins.upper) == bins.interior + 1 == bins.size - 1


def test_settlement_windows_cover_the_spool_and_every_identity_rule() -> None:
    assert LATE_ADMISSION + SETTLE_GUARD == ROLLUP_FINAL_DELAY
    # The spool keeps a record for at most 24 hours.
    assert timedelta(hours=24) < LATE_ADMISSION
    longest = max(ingestion.PROPAGATION_WINDOW, meshcore_ingestion.PROPAGATION_WINDOW)
    assert longest <= MAX_OCCURRENCE and longest < SETTLE_GUARD
