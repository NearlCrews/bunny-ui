"""Expected values for authored samples. Each case changes one condition at a time."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from bunnyui.domain.analysis import (
    AnalysisError,
    AnalysisResult,
    AnalysisScope,
    ComparisonRequest,
    ExclusionReason,
    Fact,
    Limitation,
    LinkRequest,
    Metric,
    Subject,
    Tool,
    Unit,
    WeatherOrigin,
    fact,
    pin_window,
)
from bunnyui.domain.analysis_activity import (
    Attempt,
    HourlyActivity,
    SourceActivity,
    activity_pattern,
    compare_rates,
    local_hours,
    rate_fact,
    reply_facts,
    usable_hours,
    usual_sources,
)
from bunnyui.domain.analysis_changes import (
    ChangeKind,
    Presence,
    gap_events,
    link_presence,
    move_events,
    presence_events,
    settings_events,
)
from bunnyui.domain.analysis_coverage import collecting_times, measure
from bunnyui.domain.analysis_evidence import Evidence
from bunnyui.domain.analysis_signal import (
    LinkSample,
    SettingsRecord,
    SettingsTimeline,
    compare_signal,
    group_samples,
    median_fact,
    median_series,
    numbered,
    unsettled_links,
)
from bunnyui.domain.outbound import Aliases
from bunnyui.domain.workspace import Coverage, PositionRecord, TimeRange, WorkspaceFilters

START = datetime(2026, 8, 3, tzinfo=UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)
FIRST, SECOND = TimeRange(START, START + DAY), TimeRange(START + DAY, START + 2 * DAY)
NO_SETTINGS = SettingsTimeline(())
CUSTOM = SettingsTimeline((SettingsRecord("source", START - DAY, None, "!1"),))
LONG_FAST = SettingsTimeline((SettingsRecord("source", START - DAY, "LONG_FAST", "!1", "key"),))


def sample(hour: float, snr: float | None, **changes: object) -> LinkSample:
    row = LinkSample(
        START + hour * HOUR,
        "network",
        "alpha",
        "bravo",
        "bravo",
        "source",
        "local_reception",
        snr,
    )
    return replace(row, **changes)


def samples(first_hour: float, values: list[float | None], **changes: object) -> list[LinkSample]:
    return [sample(first_hour + index, value, **changes) for index, value in enumerate(values)]


def signal(before: list[LinkSample], after: list[LinkSample], settings: SettingsTimeline):
    return compare_signal(
        group_samples(before, settings, FIRST.since),
        group_samples([*before, *after], settings, SECOND.since),
        FIRST,
        SECOND,
        limit=10,
    )


def compared(
    before: list[LinkSample], after: list[LinkSample], settings: SettingsTimeline = LONG_FAST
) -> dict[Metric, list[Fact]]:
    result = signal(before, after, settings)
    found: dict[Metric, list[Fact]] = {}
    for item in result.facts:
        found.setdefault(item.metric, []).append(item)
    return found


def excluded(
    before: list[LinkSample], after: list[LinkSample], settings: SettingsTimeline = LONG_FAST
) -> list[ExclusionReason]:
    return [item.reason for item in signal(before, after, settings).exclusions]


# Signals


def test_a_real_zero_is_a_value_and_a_missing_signal_is_not() -> None:
    groups = group_samples(samples(0, [0.0, 0.0, None, 0.0]), LONG_FAST, START)
    (group,) = groups.values()
    summary = median_fact(group, FIRST)
    assert summary is not None
    assert (summary.value, summary.sample_count, group.samples) == (0.0, 3, 4)

    (silent,) = group_samples(samples(0, [None, None]), LONG_FAST, START).values()
    assert median_fact(silent, FIRST) is None
    points = median_series(silent, FIRST).points
    assert len(points) == 24
    assert {point.value for point in points} == {None}


def test_directions_receivers_sources_and_evidence_never_share_a_group() -> None:
    rows = [
        sample(1, 5.0),
        sample(1, 5.0, transmitter="bravo", receiver="alpha", reporter="alpha"),
        sample(1, 5.0, receiver="charlie", reporter="charlie"),
        sample(1, 5.0, source_id="second"),
        sample(1, 5.0, evidence="traceroute"),
        sample(1, 5.0, reporter="delta"),
    ]
    groups = group_samples(rows, LONG_FAST, START)
    assert len(groups) == len(rows)
    assert {group.samples for group in groups.values()} == {1}


def test_a_repeated_neighbor_value_is_one_sample() -> None:
    cached = samples(0, [4.0, 4.0, 4.0, 6.0], evidence="reported_neighbor")
    (group,) = group_samples(cached, LONG_FAST, START).values()
    assert (group.samples, group.repeats, group.values) == (2, 2, [4.0, 6.0])


def test_a_repeated_neighbor_value_does_not_pass_the_start_of_a_window() -> None:
    before = samples(18, [4.0] * 6, evidence="reported_neighbor")
    after = samples(24, [4.0, 5.0, 6.0, 7.0, 8.0], evidence="reported_neighbor")
    (group,) = group_samples([*before, *after], LONG_FAST, SECOND.since).values()
    assert (group.samples, group.repeats, group.values) == (4, 1, [5.0, 6.0, 7.0, 8.0])
    # Four new values are too few, whatever the repeated one says.
    enough = samples(0, [1.0, 2.0, 3.0, 2.0, 1.0], evidence="reported_neighbor")
    assert compared([*enough, *before], after) == {}
    assert excluded([*enough, *before], after) == [ExclusionReason.TOO_FEW_SAMPLES]


def test_receptions_close_together_are_distinct_observations() -> None:
    burst = [sample(1 + index / 3600, 5.0) for index in range(5)]
    (group,) = group_samples(burst, LONG_FAST, START).values()
    summary = median_fact(group, FIRST)
    assert group.samples == 5 and summary is not None
    assert summary.sample_count == 5
    assert "distinct observation" in summary.derivation


def test_an_unaligned_window_keeps_each_value_in_its_own_hour() -> None:
    window = TimeRange(START + 10.5 * HOUR, START + 13.5 * HOUR)
    rows = [sample(10.75, 1.0), sample(11.25, 2.0), sample(13.25, 4.0)]
    (group,) = group_samples(rows, LONG_FAST, window.since).values()
    points = median_series(group, window).points
    assert [((point.since - START) / HOUR, point.value) for point in points] == [
        (10, 1.0),
        (11, 2.0),
        (12, None),
        (13, 4.0),
    ]
    assert {point.until - point.since for point in points} == {HOUR}


def test_a_change_is_later_minus_earlier_with_both_medians() -> None:
    found = compared(samples(0, [8.0] * 6), samples(24, [2.0] * 5))
    (difference,) = found[Metric.SNR_CHANGE]
    medians = found[Metric.SNR_MEDIAN]
    assert (difference.value, difference.unit, difference.sample_count) == (
        -6.0,
        Unit.DECIBEL,
        11,
    )
    assert difference.parents == tuple(item.id for item in medians)
    assert [item.window for item in medians] == [FIRST, SECOND]


def test_a_changed_setting_splits_the_comparison() -> None:
    before, after = samples(0, [8.0] * 6), samples(24, [2.0] * 6)
    changed = SettingsTimeline(
        (
            SettingsRecord("source", START - DAY, "LONG_FAST", key="long"),
            SettingsRecord("source", START + DAY, "SHORT_FAST", key="short"),
        )
    )
    assert Metric.SNR_CHANGE not in compared(before, after, changed)
    assert excluded(before, after, changed) == [ExclusionReason.SETTINGS_CHANGED]
    # The same samples without the change give a comparison, so only the setting decides.
    assert Metric.SNR_CHANGE in compared(before, after)
    assert excluded(before, after) == []


def test_a_replaced_radio_with_the_same_settings_splits_a_remote_link() -> None:
    before = samples(0, [8.0] * 6, evidence="traceroute")
    after = samples(24, [2.0] * 6, evidence="traceroute")
    replaced = SettingsTimeline(
        (
            SettingsRecord("source", START - DAY, "LONG_FAST", "!1"),
            SettingsRecord("source", START + DAY, "LONG_FAST", "!2"),
        )
    )
    assert len(group_samples([*before, *after], replaced, START)) == 2
    assert compared(before, after, replaced) == {}
    assert excluded(before, after, replaced) == [ExclusionReason.SETTINGS_CHANGED]


def recorded(*parts: tuple[str | None, str | None]) -> SettingsTimeline:
    """Record a preset and a key for the first period, and others for the second one."""
    return SettingsTimeline(
        SettingsRecord("source", START + (index * 2 - 1) * DAY, preset, "!1", key)
        for index, (preset, key) in enumerate(parts)
    )


@pytest.mark.parametrize("name", [None, "LONG_FAST"], ids=["custom", "preset"])
def test_the_key_of_the_settings_decides_a_comparison(name: str | None) -> None:
    before, after = samples(0, [8.0] * 6), samples(24, [2.0] * 6)
    whole = interval(0, 24, "connected"), interval(24, 48, "connected")
    same = recorded((name, "key-1"))
    assert [item.value for item in compared(before, after, same)[Metric.SNR_CHANGE]] == [-6.0]
    assert excluded(before, after, same) == rates(*whole, same)[1] == []
    changed = recorded((name, "key-1"), (name, "key-2"))
    assert compared(before, after, changed) == {}
    assert (
        excluded(before, after, changed)
        == rates(*whole, changed)[1]
        == [ExclusionReason.SETTINGS_CHANGED]
    )
    (event,) = settings_events(changed, SECOND)
    shown = name or "other"
    assert (event.kind, event.before, event.after) == (ChangeKind.SETTINGS_CHANGED, shown, shown)
    # Neither the event nor the groups show the keys.
    assert "key-" not in repr(event)
    subjects = {subject for subject, _ in group_samples([*before, *after], changed, START)}
    assert len(subjects) == 1 and "key-" not in repr(subjects)


@pytest.mark.parametrize(
    "parts",
    [
        (("LONG_FAST", None), ("LONG_FAST", "key")),
        (("LONG_FAST", "key"), (None, None)),
        ((None, None), (None, "key")),
        (("LONG_FAST", None), ("SHORT_FAST", "key")),
        (("LONG_FAST", None), ("SHORT_FAST", None)),
    ],
    ids=["first key", "no longer known", "first key of custom settings", "a name", "two names"],
)
def test_an_unknown_key_is_neither_a_change_nor_the_same(
    parts: tuple[tuple[str | None, str | None], ...],
) -> None:
    before, after = samples(0, [8.0] * 6), samples(24, [2.0] * 6)
    whole = interval(0, 24, "connected"), interval(24, 48, "connected")
    timeline = recorded(*parts)
    assert settings_events(timeline, SECOND) == ()
    assert compared(before, after, timeline) == {}
    assert (
        excluded(before, after, timeline)
        == rates(*whole, timeline)[1]
        == [ExclusionReason.SETTINGS_UNKNOWN]
    )


@pytest.mark.parametrize(
    "settings",
    [
        CUSTOM,
        SettingsTimeline((SettingsRecord("source", START - DAY, "LONG_FAST", "!1"),)),
        SettingsTimeline((SettingsRecord("source", START + DAY, "LONG_FAST", "!1", "key"),)),
    ],
    ids=["unknown settings", "only a name", "recorded only later"],
)
def test_settings_that_can_hide_a_change_allow_no_comparison(settings: SettingsTimeline) -> None:
    before, after = samples(0, [8.0] * 6), samples(24, [2.0] * 6)
    assert compared(before, after, settings) == {}
    assert excluded(before, after, settings) == [ExclusionReason.SETTINGS_UNKNOWN]
    # A source that never records its settings is compared, and the result names that limit.
    assert Metric.SNR_CHANGE in compared(before, after, NO_SETTINGS)


def test_groups_with_equal_values_stay_apart_and_name_no_radio() -> None:
    rows = samples(0, [4.0] * 5) + samples(5, [4.0] * 5) + samples(10, [4.0] * 5)
    used = SettingsTimeline(
        SettingsRecord("source", START + hour * HOUR, "LONG_FAST", radio, "secret")
        for hour, radio in ((0, "!2"), (5, "!1"), (10, "!2"))
    )
    (groups,) = numbered(group_samples(rows, used, START))
    facts = [median_fact(group, FIRST) for group in groups.values()]
    found = [(item.subject.setup, item.value, item.sample_count) for item in facts if item]
    assert found == [(1, 4.0, 10), (2, 4.0, 5)]
    assert "secret" not in repr(facts) and "!1" not in repr(facts)
    # The number belongs to the whole result, so a radio keeps it in the second period.
    first = group_samples(rows[:10], used, START)
    second = group_samples(rows[5:10], used, START)
    before, after = numbered(first, second)
    assert [group.subject.setup for group in before.values()] == [1, 2]
    assert [group.subject.setup for group in after.values()] == [2]
    (single,) = numbered(second)
    assert [group.subject.setup for group in single.values()] == [None]


def neighbors(first: float, last: float, step: float, value: float = 4.0) -> list[LinkSample]:
    count = round((last - first) / step) + 1
    return [
        sample(first + index * step, value, evidence="reported_neighbor") for index in range(count)
    ]


def test_a_first_report_after_the_detail_floor_can_repeat_a_removed_one() -> None:
    def counted(rows: list[LinkSample], floor: float | None) -> list[int]:
        limit = START + floor * HOUR if floor is not None else None
        return [group.samples for group in group_samples(rows, NO_SETTINGS, START, limit).values()]

    rows = neighbors(6, 24, 6)
    # From 6 to 18 hours the cache can hold one value, and the report at 24 is a new one.
    assert counted(rows, None) == [2]
    assert counted(rows, 0) == [1]
    assert counted(rows, -7) == [2]


@pytest.mark.parametrize(
    ("rows", "settled"),
    [
        (neighbors(6, 24, 6), False),
        (neighbors(13, 24, 6), True),
        (neighbors(-20, 24, 4), False),
        ([*neighbors(-20, -8, 4, 5.0), *neighbors(-4, 24, 4)], True),
        ([*neighbors(-20, -16, 4), *neighbors(-3, 24, 4)], True),
        # What follows the first report of the window decides nothing about it.
        ([*neighbors(0, 4, 4), *neighbors(8, 24, 4, 5.0)], False),
        # A link without a report in the window needs no history.
        (neighbors(-20, -4, 4), True),
    ],
    ids=["close", "after a pause", "one value", "new value", "pause", "later value", "old link"],
)
def test_only_a_run_without_a_start_needs_more_history(
    rows: list[LinkSample], settled: bool
) -> None:
    known = START - 24 * HOUR if rows[0].observed_at < START else START
    assert (not unsettled_links(rows, START, known)) == settled


def test_unlike_receivers_and_sparse_samples_are_left_out() -> None:
    before = samples(0, [8.0] * 6)
    other = samples(24, [2.0] * 6, receiver="charlie", reporter="charlie")
    assert compared(before, other) == {}
    assert excluded(before, other) == [ExclusionReason.ONLY_ONE_PERIOD] * 2
    few = samples(24, [2.0] * 4)
    assert compared(before, few) == {}
    assert excluded(before, few) == [ExclusionReason.TOO_FEW_SAMPLES]


# Coverage and rates


def interval(since: float, until: float, state: str, source: str = "source") -> Coverage:
    assert state in {"connected", "gap", "limited", "unknown"}
    return Coverage(source, START + since * HOUR, START + until * HOUR, state, "Fictional")  # pyright: ignore[reportArgumentType]


def test_a_change_inside_a_second_takes_no_time_from_the_collection() -> None:
    change = START + timedelta(seconds=1799.5)
    window = TimeRange(START, START + HOUR)
    rows = [
        Coverage("source", window.since, change, "connected", "Fictional"),
        Coverage("source", change, window.until, "limited", "Fictional"),
    ]
    (row,) = measure(rows, window, ["source"])
    assert (row.collecting_seconds, row.unknown_seconds, row.total_seconds) == (3600, 0, 3600)
    rate = rate_fact(SourceActivity("source", 7, 7), row, window)
    assert rate is not None and (rate.value, rate.denominator) == (7.0, 3600)


def test_coverage_counts_each_second_once_and_the_worst_state_wins() -> None:
    rows = [interval(0, 20, "connected"), interval(10, 12, "gap"), interval(11, 14, "limited")]
    (row,) = measure(rows, FIRST, ["source"], {"source": 7})
    assert (row.connected_seconds, row.gap_seconds, row.limited_seconds, row.unknown_seconds) == (
        16 * 3600,
        2 * 3600,
        2 * 3600,
        4 * 3600,
    )
    assert (row.total_seconds, row.dropped) == (24 * 3600, 7)


def test_collecting_times_add_up_to_the_collecting_seconds() -> None:
    rows = [interval(0, 20, "connected"), interval(10, 12, "gap"), interval(12, 14, "limited")]
    assert collecting_times(rows, FIRST, ["source", "silent"]) == {
        "source": (
            TimeRange(START, START + 10 * HOUR),
            TimeRange(START + 12 * HOUR, START + 20 * HOUR),
        ),
        "silent": (),
    }


GATEWAY = frozenset({("alpha", "gateway_reported_reception")})
OTHER_GATEWAY = frozenset({("bravo", "gateway_reported_reception")})
NOBODY: frozenset[tuple[str, str]] = frozenset()


def rates(
    before: Coverage,
    after: Coverage,
    settings: SettingsTimeline = LONG_FAST,
    receptions: tuple[int, int] = (240, 120),
    receivers: tuple[frozenset[tuple[str, str]], ...] = (GATEWAY, GATEWAY),
) -> tuple[list[tuple[Metric, float]], list[ExclusionReason], tuple[Limitation, ...]]:
    first, second = (
        {"source": SourceActivity("source", count + 7, count, found)}
        for count, found in zip(receptions, receivers, strict=True)
    )
    result = compare_rates(
        first,
        second,
        measure([before], FIRST, ["source"]),
        measure([after], SECOND, ["source"]),
        settings,
        FIRST,
        SECOND,
    )
    return (
        [(item.metric, item.value) for item in result.facts],
        [item.reason for item in result.exclusions],
        result.limitations,
    )


def test_half_the_receptions_in_half_the_time_are_the_same_rate() -> None:
    facts, exclusions, limits = rates(interval(0, 24, "connected"), interval(24, 36, "connected"))
    assert facts == [
        (Metric.RECEPTION_RATE, 10.0),
        (Metric.RECEPTION_RATE, 10.0),
        (Metric.RECEPTION_RATE_CHANGE, 0.0),
    ]
    assert exclusions == []
    assert limits == (Limitation.COVERAGE_DIFFERS,)


def test_a_change_is_calculated_before_the_rates_are_rounded() -> None:
    before = interval(0, 7150 / 3600, "connected")
    after = interval(24, 24 + 7246 / 3600, "connected")
    facts, _, _ = rates(before, after, receptions=(1, 1))
    assert facts == [
        (Metric.RECEPTION_RATE, 0.5),
        (Metric.RECEPTION_RATE, 0.5),
        (Metric.RECEPTION_RATE_CHANGE, -0.01),
    ]


@pytest.mark.parametrize(
    ("settings", "receivers", "reason"),
    [
        (NO_SETTINGS, (GATEWAY, OTHER_GATEWAY), ExclusionReason.RECEIVERS_CHANGED),
        # Silence does not show whether the same gateway still listened.
        (NO_SETTINGS, (GATEWAY, NOBODY), ExclusionReason.RECEIVERS_CHANGED),
        (LONG_FAST, (GATEWAY, OTHER_GATEWAY), ExclusionReason.RECEIVERS_CHANGED),
        # A recorded radio is itself the receiver.
        (LONG_FAST, (GATEWAY, NOBODY), None),
        (NO_SETTINGS, (GATEWAY, GATEWAY), None),
        (CUSTOM, (GATEWAY, GATEWAY), ExclusionReason.SETTINGS_UNKNOWN),
    ],
)
def test_a_rate_change_needs_the_same_receivers(
    settings: SettingsTimeline,
    receivers: tuple[frozenset[tuple[str, str]], ...],
    reason: ExclusionReason | None,
) -> None:
    whole = interval(0, 24, "connected"), interval(24, 48, "connected")
    facts, exclusions, _ = rates(*whole, settings, receivers=receivers)
    assert dict(facts)[Metric.RECEPTION_RATE] == 5.0
    assert (Metric.RECEPTION_RATE_CHANGE in dict(facts)) == (reason is None)
    assert exclusions == ([] if reason is None else [reason])


def test_an_outage_has_no_rate_instead_of_a_rate_of_zero() -> None:
    facts, exclusions, _ = rates(interval(0, 24, "connected"), interval(24, 48, "gap"))
    assert facts == [(Metric.RECEPTION_RATE, 10.0)]
    assert exclusions == [ExclusionReason.NO_COLLECTION]


@pytest.mark.parametrize(
    "record",
    [
        SettingsRecord("source", START + 30 * HOUR, "SHORT_FAST", "!1", "other"),
        SettingsRecord("source", START + 30 * HOUR, "LONG_FAST", "!2"),
    ],
    ids=["other settings", "another radio"],
)
def test_rates_of_unlike_receivers_are_not_compared(record: SettingsRecord) -> None:
    changed = SettingsTimeline(
        (SettingsRecord("source", START - DAY, "LONG_FAST", "!1", "key"), record)
    )
    whole = interval(0, 24, "connected"), interval(24, 48, "connected")
    facts, exclusions, _ = rates(*whole, changed)
    assert Metric.RECEPTION_RATE_CHANGE not in dict(facts)
    assert exclusions == [ExclusionReason.SETTINGS_CHANGED]


def test_unrecorded_settings_are_stated() -> None:
    whole = interval(0, 24, "connected"), interval(24, 48, "connected")
    assert rates(*whole, NO_SETTINGS)[2] == (Limitation.SETTINGS_UNRECORDED,)


def test_a_reply_rate_counts_only_finished_attempts() -> None:
    states = ["completed", "no_response", "no_response", "rejected", "canceled", "outcome_unknown"]
    rows = [Attempt(START, "source", "network", "alpha", "traceroute", state) for state in states]
    (rate,) = reply_facts(rows, FIRST)
    assert (rate.value, rate.sample_count, rate.denominator) == (0.3333, 1, 3)
    assert reply_facts(rows[3:], FIRST) == ()


@pytest.mark.parametrize("operation", ["direct_text", "channel_text", "reply", "tapback"])
def test_an_acknowledged_message_is_no_reply(operation: str) -> None:
    rows = [
        Attempt(START, "source", "network", "alpha", kind, "completed")
        for kind in (operation, "traceroute")
    ]
    assert [item.subject.evidence for item in reply_facts(rows, FIRST)] == ["traceroute"]


def test_a_rate_without_its_attempts_cannot_exist() -> None:
    for denominator in (None, 0):
        with pytest.raises(ValueError, match="number of attempts"):
            fact(
                Metric.RESPONSE_RATE,
                1.0,
                FIRST,
                Subject(node_id="alpha"),
                samples=1,
                derivation="Authored",
                denominator=denominator,
            )


def test_a_weather_value_names_its_origin() -> None:
    origin = WeatherOrigin("provider", "product", "model", "cell", None, START)
    with pytest.raises(ValueError, match="origin"):
        fact(
            Metric.TEMPERATURE,
            1.0,
            FIRST,
            Subject(site_id="site"),
            samples=1,
            derivation="Authored",
            weather=origin,
        )


# Patterns


def pattern(counts: dict[int, int], days: int, *, gap: tuple[int, int] | None = None):
    window = TimeRange(START, START + days * DAY)
    rows = [interval(0, 24 * days, "connected")]
    if gap is not None:
        rows.append(interval(*gap, "gap"))
    hours = [HourlyActivity(START + hour * HOUR, count) for hour, count in counts.items()]
    usable = usable_hours(rows, local_hours(window, "UTC"), ["source"])
    return activity_pattern(hours, usable, window, "day", "UTC", Subject(), limit=10), usable


def test_an_unusual_hour_stands_out_and_an_outage_does_not() -> None:
    counts = {hour: 20 for hour in range(7 * 24)}
    counts[75] = 90
    for hour in range(100, 104):
        counts[hour] = 0
    found, usable = pattern(counts, 7, gap=(100, 104))
    unusual = [item for item in found.facts if item.metric is Metric.PACKETS_IN_HOUR]
    assert [(item.value, item.window.since) for item in unusual] == [(90.0, START + 75 * HOUR)]
    assert len(usable) == 7 * 24 - 4
    # Without the gap, the same silence is unusual.
    assert unusual[0].derivation.count("square root") == 1 and not found.truncated
    silent, _ = pattern(counts, 7)
    zeros = [item for item in silent.facts if item.metric is Metric.PACKETS_IN_HOUR]
    assert sorted(item.value for item in zeros) == [0.0, 0.0, 0.0, 0.0, 90.0]


def test_a_young_installation_has_usual_sources() -> None:
    window = TimeRange(START, START + 28 * DAY)
    late = replace(interval(27 * 24, 28 * 24, "connected"), source_id="late")
    rows = [interval(18 * 24, 28 * 24, "connected"), late]
    # The first source started after 18 days, and the other one only on the last day.
    assert usual_sources(rows, window, ["source", "late"]) == ("source",)
    assert usual_sources([interval(0, 24, "connected")], window, ["source"]) == ()
    assert usual_sources([interval(0, 24, "gap")], window, ["source"]) == ()


def test_a_model_never_sees_a_date_for_a_typical_hour() -> None:
    found, _ = pattern({hour: hour % 24 for hour in range(7 * 24)}, 7)
    result = AnalysisResult(
        Tool.PATTERNS,
        1,
        "",
        START + 7 * DAY,
        False,
        TimeRange(START, START + 7 * DAY),
        None,
        WorkspaceFilters(),
        series=found.series,
    )
    [shown] = Evidence().add(result, Aliases())["series"]
    assert shown["first_utc_hour"] == "00:00"
    assert shown["values"] == [float(hour) for hour in range(24)]
    assert "first_point_since" not in shown


def test_too_few_days_show_no_pattern() -> None:
    found, _ = pattern({hour: 20 for hour in range(72)}, 3)
    assert found.facts == ()
    assert Limitation.HISTORY_TOO_SHORT in found.limitations
    assert {point.value for point in found.series[0].points} == {None}


def test_a_pattern_follows_local_time_across_a_clock_change() -> None:
    since = datetime(2026, 10, 29, tzinfo=UTC)
    window = TimeRange(since, since + 8 * DAY)
    hours: list[HourlyActivity] = []
    for index in range(8 * 24):
        start = since + index * HOUR
        # Noon in New York is 16:00 UTC until November 1, and 17:00 UTC from then on.
        noon = 16 if start < datetime(2026, 11, 1, 6, tzinfo=UTC) else 17
        hours.append(HourlyActivity(start, 100 if start.hour == noon else 10))
    usable = [row.start for row in hours]
    found = activity_pattern(hours, usable, window, "day", "America/New_York", Subject(), limit=10)
    assert found.series[0].points[12].value == 100.0
    assert not [item for item in found.facts if item.metric is Metric.PACKETS_IN_HOUR]


def test_a_result_says_that_it_lists_only_some_unusual_hours() -> None:
    counts = {hour: 20 for hour in range(28 * 24)}
    counts.update({hour * 25: 200 for hour in range(11)})
    found, _ = pattern(counts, 28)
    unusual = [item for item in found.facts if item.metric is Metric.PACKETS_IN_HOUR]
    assert len(unusual) == 10 and found.truncated


def slots(zone: str, since: datetime, hours: float) -> list[str]:
    window = TimeRange(since, since + hours * HOUR)
    return [f"{at.astimezone(ZoneInfo(zone)):%d %H:%M}" for at in local_hours(window, zone)]


def test_hours_follow_the_local_clock() -> None:
    # Midnight UTC is 05:30 in Kolkata, so the first full hour begins half an hour later.
    assert slots("Asia/Kolkata", START, 2) == ["03 06:00"]
    assert slots("Asia/Kathmandu", START, 2) == ["03 06:00"]
    assert slots("UTC", START + HOUR / 2, 2) == ["03 01:00"]
    # Lord Howe Island turns its clock back by half an hour at 02:00 on April 5.
    back = datetime(2026, 4, 4, 13, tzinfo=UTC)
    assert slots("Australia/Lord_Howe", back, 5) == ["05 00:00", "05 02:00", "05 03:00"]
    # It turns its clock forward at 02:00 on October 4, so that hour is short.
    forward = datetime(2026, 10, 3, 13, 0, tzinfo=UTC)
    assert slots("Australia/Lord_Howe", forward, 4) == ["04 00:00", "04 01:00", "04 03:00"]


def test_a_repeated_hour_does_not_replace_a_missing_day() -> None:
    since = datetime(2026, 10, 30, 4, tzinfo=UTC)
    window = TimeRange(since, since + 3 * DAY + HOUR)
    usable = local_hours(window, "America/New_York")
    hours = [HourlyActivity(start, 20) for start in usable]
    assert slots("America/New_York", since, 73).count("01 01:00") == 0
    found = activity_pattern(hours, usable, window, "day", "America/New_York", Subject(), limit=10)
    assert found.series[0].points[1].value is None


def test_an_unknown_time_zone_is_refused() -> None:
    with pytest.raises(AnalysisError, match="invalid_time_zone"):
        local_hours(FIRST, "../etc")
    with pytest.raises(AnalysisError, match="invalid_time_zone"):
        activity_pattern([], [], FIRST, "day", "../etc", Subject(), limit=10)


# Changes


def presence(node: str, hour: float, count: int, *sources: str) -> Presence:
    at = START + hour * HOUR
    return Presence(Subject(node_id=node), count, at, at, frozenset(sources or ("source",)))


def seen(before: list[Presence], after: list[Presence], earlier: str, later: str):
    return [
        (item.kind, item.subject.node_id)
        for item in presence_events(
            before,
            after,
            ChangeKind.NODE_APPEARED,
            ChangeKind.NODE_NOT_HEARD,
            {"source": measure([interval(0, 24, earlier)], FIRST, ["source"])[0]},
            {"source": measure([interval(24, 48, later)], SECOND, ["source"])[0]},
        )
    ]


def test_absence_needs_a_source_that_was_collecting() -> None:
    before = [presence("alpha", 1, 9), presence("rare", 1, 4)]
    after = [presence("bravo", 30, 1)]
    assert seen(before, after, "connected", "connected") == [
        (ChangeKind.NODE_APPEARED, "bravo"),
        (ChangeKind.NODE_NOT_HEARD, "alpha"),
    ]
    assert seen(before, [], "connected", "gap") == []
    assert seen([], after, "gap", "connected") == []


def test_another_source_says_nothing_about_an_absence() -> None:
    whole = [interval(0, 48, "connected", "other"), interval(0, 24, "connected")]

    def events(before: list[Presence], after: list[Presence]) -> list[ChangeKind]:
        coverage = [
            {row.source_id: row for row in measure(whole, window, ["source", "other"])}
            for window in (FIRST, SECOND)
        ]
        kinds = ChangeKind.NODE_APPEARED, ChangeKind.NODE_NOT_HEARD
        return [item.kind for item in presence_events(before, after, *kinds, *coverage)]

    # The first source stopped after the first day, and only the other one still collects.
    assert events([presence("alpha", 1, 9)], []) == []
    assert events([presence("alpha", 1, 9, "source", "other")], []) == []
    assert events([presence("alpha", 1, 9, "other")], []) == [ChangeKind.NODE_NOT_HEARD]
    assert events([], [presence("alpha", 30, 1, "other")]) == [ChangeKind.NODE_APPEARED]


def test_repeated_neighbor_reports_do_not_make_a_link_disappear() -> None:
    kinds = ChangeKind.LINK_APPEARED, ChangeKind.LINK_NOT_SEEN
    coverage = [
        {"source": measure([interval(0, 48, "connected")], window, ["source"])[0]}
        for window in (FIRST, SECOND)
    ]

    def events(values: list[float | None]) -> list[tuple[ChangeKind, float | None]]:
        rows = samples(1, values, evidence="reported_neighbor")
        before = link_presence(group_samples(rows, LONG_FAST, FIRST.since).values())
        return [(item.kind, item.amount) for item in presence_events(before, (), *kinds, *coverage)]

    assert events([4.0] * 5) == []
    assert events([4.0, 5.0, 4.0, 5.0, 4.0]) == [(ChangeKind.LINK_NOT_SEEN, 5.0)]


def test_touching_gaps_are_one_event_and_short_ones_are_none() -> None:
    rows = [interval(1, 2, "gap"), interval(2, 4, "gap"), interval(6, 6.05, "gap")]
    (event,) = gap_events(rows)
    assert (event.at, event.until, event.amount) == (START + HOUR, START + 4 * HOUR, 3.0)


def test_a_replaced_radio_is_named_without_its_id() -> None:
    timeline = SettingsTimeline(
        (
            SettingsRecord("source", START, "LONG_FAST", "!11111111", "long"),
            SettingsRecord("source", START + HOUR, "SHORT_FAST", "!22222222", "short"),
        )
    )
    events = settings_events(timeline, FIRST)
    assert [(item.kind, item.before, item.after) for item in events] == [
        (ChangeKind.RADIO_REPLACED, None, None),
        (ChangeKind.SETTINGS_CHANGED, "LONG_FAST", "SHORT_FAST"),
    ]
    assert settings_events(timeline, SECOND) == ()


def position(longitude: float, hour: float, **changes: object) -> PositionRecord:
    at = START + hour * HOUR
    row = PositionRecord("p", "alpha", longitude, 0.5, None, at, "reported", received_at=at)
    return replace(row, **changes)


def test_a_move_must_exceed_its_uncertainty() -> None:
    first, last = position(10.0, 1), position(10.02, 30)
    (event,) = move_events({"alpha": first}, {"alpha": last}, SECOND)
    assert (event.kind, event.amount, event.unit) == (ChangeKind.NODE_MOVED, 2.2, Unit.KILOMETERS)
    coarse = {"precision_bits": 13}
    vague = position(10.0, 1, **coarse), position(10.02, 30, **coarse)
    assert move_events({"alpha": vague[0]}, {"alpha": vague[1]}, SECOND) == ()
    corrected = position(10.02, 30, origin="operator_override")
    assert move_events({"alpha": first}, {"alpha": corrected}, SECOND) == ()


# Requests


def test_equal_content_has_an_equal_id() -> None:
    def named(value: float) -> str:
        return fact(Metric.SNR_MEDIAN, value, FIRST, Subject(), samples=1, derivation="Authored").id

    assert named(1.0) == named(1.0) != named(1.5)


def test_medians_with_other_spreads_are_other_facts() -> None:
    def shown(values: list[float | None]) -> Fact:
        (group,) = group_samples(samples(0, values), LONG_FAST, START).values()
        summary = median_fact(group, FIRST)
        assert summary is not None
        return summary

    near, far = shown([4.0, 4.5, 5.0, 5.5, 6.0]), shown([-9.0, -8.0, 5.0, 8.0, 9.0])
    assert (near.value, near.sample_count) == (far.value, far.sample_count)
    assert near.spread != far.spread and near.id != far.id


def test_requests_are_checked_before_any_read() -> None:
    scope = AnalysisScope(SECOND)
    with pytest.raises(AnalysisError, match="invalid_link"):
        LinkRequest(scope, "alpha", "alpha")
    with pytest.raises(AnalysisError, match="invalid_baseline"):
        ComparisonRequest(scope, TimeRange(START, SECOND.since + HOUR))
    with pytest.raises(AnalysisError, match="invalid_baseline"):
        ComparisonRequest(scope, TimeRange(SECOND.until, SECOND.until + DAY))
    with pytest.raises(AnalysisError, match="invalid_time_range"):
        AnalysisScope(TimeRange(START, START + 32 * DAY))


def test_a_window_never_passes_the_cutoff() -> None:
    clock = START + 36 * HOUR
    assert pin_window(SECOND, clock, DAY) == TimeRange(SECOND.since, clock)
    assert pin_window(None, clock, DAY, START + 30 * HOUR).since == START + 30 * HOUR
    with pytest.raises(AnalysisError, match="window_after_cutoff"):
        pin_window(TimeRange(clock, clock + HOUR), clock, DAY)
