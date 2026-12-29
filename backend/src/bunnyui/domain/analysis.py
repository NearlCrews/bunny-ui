"""Typed, bounded results of the deterministic mesh calculations.

Every result states its cutoff, its window, its sample counts, and its limits. A fact is
immutable, and its ID follows from its content, so the same calculation over the same data
names the same fact. Nothing here contains prose that a model wrote.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Literal

from bunnyui.domain.observations import require_utc
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters, WorkspaceQuery

# Increase this when a calculation gives another value for the same data.
METHOD_VERSION = 2
MAX_FACTS = 200
MAX_SERIES = 40
MAX_POINTS = 800
MAX_EVENTS = 100
MAX_EXCLUSIONS = 50
# Fewer known signal values than this describe single packets, not a link.
MIN_SIGNAL_SAMPLES = 5
# Fewer comparable hours or days than this do not show a pattern.
MIN_OCCURRENCES = 4


class AnalysisError(ValueError):
    """A request that the calculations cannot answer, with a public code."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code = code
        self.status = status


class Unit(StrEnum):
    COUNT = "count"
    DECIBEL = "dB"
    RATIO = "ratio"
    PER_HOUR = "per hour"
    HOURS = "h"
    KILOMETERS = "km"
    CELSIUS = "degC"
    PERCENT = "%"
    HECTOPASCAL = "hPa"
    METERS_PER_SECOND = "m/s"
    MILLIMETERS = "mm"
    WATTS_PER_SQUARE_METER = "W/m2"


class Metric(StrEnum):
    NODES_HEARD = "nodes_heard"
    LOGICAL_PACKETS = "logical_packets"
    RECEPTIONS = "receptions"
    EXCLUDED_OBSERVATIONS = "excluded_observations"
    LINK_DIRECTIONS = "link_directions"
    LINK_SAMPLES = "link_samples"
    COLLECTION_SHARE = "collection_share"
    OBSERVATIONS_LOST = "observations_lost"
    SNR_MEDIAN = "snr_median"
    SNR_CHANGE = "snr_change"
    RECEPTION_RATE = "reception_rate"
    RECEPTION_RATE_CHANGE = "reception_rate_change"
    RESPONSE_RATE = "response_rate"
    TYPICAL_PACKETS = "typical_packets"
    PACKETS_IN_HOUR = "packets_in_hour"
    BATTERY_LEVEL = "battery_level"
    TEMPERATURE = "temperature"
    TEMPERATURE_LOW = "temperature_low"
    HUMIDITY = "humidity"
    PRESSURE = "pressure"
    WIND_SPEED = "wind_speed"
    WIND_GUST = "wind_gust"
    PRECIPITATION = "precipitation"
    SOLAR_RADIATION = "solar_radiation"


@dataclass(frozen=True)
class MetricDefinition:
    label: str
    unit: Unit
    # The value describes a difference, so its sign is a direction.
    change: bool = False
    # The value is meaningless without the number of attempts or the observed time.
    needs_denominator: bool = False


METRICS: Mapping[Metric, MetricDefinition] = {
    Metric.NODES_HEARD: MetricDefinition("Radios heard", Unit.COUNT),
    Metric.LOGICAL_PACKETS: MetricDefinition("Packets", Unit.COUNT),
    Metric.RECEPTIONS: MetricDefinition("Receptions", Unit.COUNT),
    Metric.EXCLUDED_OBSERVATIONS: MetricDefinition("Copies that do not count", Unit.COUNT),
    Metric.LINK_DIRECTIONS: MetricDefinition("Link directions with evidence", Unit.COUNT),
    Metric.LINK_SAMPLES: MetricDefinition("Distinct observations of the link", Unit.COUNT),
    Metric.COLLECTION_SHARE: MetricDefinition(
        "Time with collection", Unit.RATIO, needs_denominator=True
    ),
    Metric.OBSERVATIONS_LOST: MetricDefinition("Observations lost", Unit.COUNT),
    Metric.SNR_MEDIAN: MetricDefinition("Median SNR", Unit.DECIBEL),
    Metric.SNR_CHANGE: MetricDefinition("Change of the median SNR", Unit.DECIBEL, change=True),
    Metric.RECEPTION_RATE: MetricDefinition(
        "Receptions per hour of collection", Unit.PER_HOUR, needs_denominator=True
    ),
    Metric.RECEPTION_RATE_CHANGE: MetricDefinition(
        "Change of the receptions per hour", Unit.PER_HOUR, change=True
    ),
    Metric.RESPONSE_RATE: MetricDefinition(
        "Requests that got a reply", Unit.RATIO, needs_denominator=True
    ),
    Metric.TYPICAL_PACKETS: MetricDefinition("Typical packets per hour", Unit.PER_HOUR),
    Metric.PACKETS_IN_HOUR: MetricDefinition("Packets in one hour", Unit.COUNT),
    Metric.BATTERY_LEVEL: MetricDefinition("Average battery level", Unit.PERCENT),
    Metric.TEMPERATURE: MetricDefinition("Median air temperature", Unit.CELSIUS),
    Metric.TEMPERATURE_LOW: MetricDefinition("Lowest air temperature", Unit.CELSIUS),
    Metric.HUMIDITY: MetricDefinition("Median relative humidity", Unit.PERCENT),
    Metric.PRESSURE: MetricDefinition("Median surface pressure", Unit.HECTOPASCAL),
    Metric.WIND_SPEED: MetricDefinition("Median wind speed", Unit.METERS_PER_SECOND),
    Metric.WIND_GUST: MetricDefinition("Highest wind gust", Unit.METERS_PER_SECOND),
    # An amount over the whole time, and never a rate.
    Metric.PRECIPITATION: MetricDefinition("Precipitation amount", Unit.MILLIMETERS),
    Metric.SOLAR_RADIATION: MetricDefinition(
        "Average solar radiation", Unit.WATTS_PER_SQUARE_METER
    ),
}

# What a value describes. Only `observed` comes from this mesh.
type Basis = Literal["observed", "forecast", "reanalysis"]


@dataclass(frozen=True)
class Subject:
    """What a value is about. A link always names both ends and who reported it."""

    network_id: str | None = None
    source_id: str | None = None
    node_id: str | None = None
    transmitter: str | None = None
    receiver: str | None = None
    reporter: str | None = None
    evidence: str | None = None
    # The preset of the source's radio. None means custom settings, or no record for the time.
    settings: str | None = None
    # Counts the radios and settings of one link and source, when a result has several.
    setup: int | None = None
    site_id: str | None = None

    def __post_init__(self) -> None:
        ends = (self.transmitter, self.receiver, self.reporter)
        if any(ends) and not all(ends):
            raise ValueError("a link names its transmitter, its receiver, and its reporter")

    @property
    def node_ids(self) -> tuple[str, ...]:
        ids = (self.node_id, self.transmitter, self.receiver, self.reporter)
        return tuple(dict.fromkeys(id for id in ids if id is not None))


@dataclass(frozen=True)
class WeatherOrigin:
    """Where a weather value comes from, and when it was issued and fetched."""

    provider: str
    product: str
    model: str
    cell: str
    # Unset when the product has no run time. Values can come from several forecasts, and then
    # this is the time of the first one.
    issued_at: datetime | None
    # The last time at which one of the values was fetched.
    acquired_at: datetime
    last_issued_at: datetime | None = None


@dataclass(frozen=True)
class Fact:
    id: str
    metric: Metric
    value: float
    unit: Unit
    subject: Subject
    window: TimeRange
    # How many observations the value summarizes.
    sample_count: int
    # Attempts for a response rate, and seconds of collection for a rate over time.
    denominator: int | None
    basis: Basis
    # The rule that produced the value, in words.
    derivation: str
    # The middle half of the samples, when a median summarizes them.
    spread: tuple[float, float] | None = None
    # Facts that this one was calculated from.
    parents: tuple[str, ...] = ()
    weather: WeatherOrigin | None = None
    # The place in a repeated cycle, in local time, such as "Monday 14:00".
    slot: str | None = None

    def __post_init__(self) -> None:
        definition = METRICS[self.metric]
        if self.unit is not definition.unit:
            raise ValueError("the unit does not belong to the metric")
        if definition.needs_denominator and (self.denominator is None or self.denominator <= 0):
            raise ValueError("this metric needs the number of attempts or the observed time")
        if self.sample_count < 0:
            raise ValueError("a sample count cannot be negative")
        if (self.basis == "observed") != (self.weather is None):
            raise ValueError("a weather value names its origin, and no other value has one")


@dataclass(frozen=True)
class Point:
    since: datetime
    until: datetime
    # Unset for a period without a known value, and for an amount that misses a part of the
    # period. It is never shown as zero.
    value: float | None
    sample_count: int


@dataclass(frozen=True)
class Series:
    id: str
    metric: Metric
    unit: Unit
    subject: Subject
    basis: Basis
    points: tuple[Point, ...]
    derivation: str
    weather: WeatherOrigin | None = None


class ChangeKind(StrEnum):
    COLLECTION_STOPPED = "collection_stopped"
    OBSERVATIONS_LOST = "observations_lost"
    SETTINGS_CHANGED = "settings_changed"
    RADIO_REPLACED = "radio_replaced"
    SOURCE_RECONFIGURED = "source_reconfigured"
    LINK_APPEARED = "link_appeared"
    LINK_NOT_SEEN = "link_not_seen"
    NODE_APPEARED = "node_appeared"
    NODE_NOT_HEARD = "node_not_heard"
    NODE_MOVED = "node_moved"


@dataclass(frozen=True)
class ChangeEvent:
    id: str
    kind: ChangeKind
    at: datetime
    until: datetime | None
    subject: Subject
    # Short closed labels, such as a settings name or an outcome. Never free text.
    before: str | None = None
    after: str | None = None
    # A distance, a duration, or a count that the kind defines.
    amount: float | None = None
    unit: Unit | None = None


@dataclass(frozen=True)
class SourceCoverage:
    """How long one source collected during a window. The four durations add up to it.

    The lost observations are a separate count.
    """

    source_id: str
    connected_seconds: int
    limited_seconds: int
    gap_seconds: int
    unknown_seconds: int
    dropped: int

    @property
    def total_seconds(self) -> int:
        return (
            self.connected_seconds + self.limited_seconds + self.gap_seconds + self.unknown_seconds
        )

    @property
    def collecting_seconds(self) -> int:
        """A limited source still collects, and the result says that it is limited."""
        return self.connected_seconds + self.limited_seconds


class ExclusionReason(StrEnum):
    """Why a comparison leaves something out instead of showing a misleading value."""

    SETTINGS_CHANGED = "settings_changed"
    ONLY_ONE_PERIOD = "only_one_period"
    TOO_FEW_SAMPLES = "too_few_samples"
    NO_COLLECTION = "no_collection"
    # At least part of the settings is unknown, so a change could be hidden.
    SETTINGS_UNKNOWN = "settings_unknown"
    # The packets of a source came through other receivers, or in another way.
    RECEIVERS_CHANGED = "receivers_changed"


@dataclass(frozen=True)
class Exclusion:
    reason: ExclusionReason
    subject: Subject
    metric: Metric | None = None


class Limitation(StrEnum):
    OBSERVED_ONLY = "observed_only"
    SNR_CONDITIONAL = "snr_conditional"
    COLLECTION_GAPS = "collection_gaps"
    COLLECTION_LIMITED = "collection_limited"
    OBSERVATIONS_LOST = "observations_lost"
    SETTINGS_UNRECORDED = "settings_unrecorded"
    SAMPLES_DEPENDENT = "samples_dependent"
    MANY_COMPARISONS = "many_comparisons"
    HISTORY_TOO_SHORT = "history_too_short"
    NOT_LOSS = "not_loss"
    COVERAGE_DIFFERS = "coverage_differs"
    PERIOD_NOT_FINISHED = "period_not_finished"
    OUTPUT_TRUNCATED = "output_truncated"
    WEATHER_MODELED = "weather_modeled"
    WEATHER_MISSING = "weather_missing"
    WEATHER_PARTIAL = "weather_partial"
    WEATHER_NOT_CAUSE = "weather_not_cause"
    REANALYSIS_LATER = "reanalysis_later"
    REANALYSIS_MISSING = "reanalysis_missing"
    WEATHER_SITE_FAR = "weather_site_far"
    POSITION_UNKNOWN = "position_unknown"


# These hold for every calculation. All others come from the data at hand.
METHOD_LIMITS = frozenset(
    {
        Limitation.OBSERVED_ONLY,
        Limitation.SNR_CONDITIONAL,
        Limitation.SAMPLES_DEPENDENT,
        Limitation.NOT_LOSS,
        Limitation.WEATHER_MODELED,
        Limitation.WEATHER_NOT_CAUSE,
    }
)
LIMITATION_TEXT: Mapping[Limitation, str] = {
    Limitation.OBSERVED_ONLY: (
        "BunnyUI counts only what your connections heard. "
        "A radio that is missing here may still be active."
    ),
    Limitation.SNR_CONDITIONAL: (
        "SNR exists only for packets that arrived. It says nothing about missing packets."
    ),
    Limitation.COLLECTION_GAPS: (
        "At least one connection did not work for part of this time, or its state is unknown."
    ),
    Limitation.COLLECTION_LIMITED: "At least one connection worked only with limits.",
    Limitation.OBSERVATIONS_LOST: "Some observations were lost before they could be stored.",
    Limitation.SETTINGS_UNRECORDED: (
        "BunnyUI has no record of the radio settings for part of this time, "
        "so it may have missed a change."
    ),
    Limitation.SAMPLES_DEPENDENT: (
        "Packets close together in time are not independent, so no error range is shown."
    ),
    Limitation.MANY_COMPARISONS: (
        "Many hours were checked, so a few unusual ones are expected by chance."
    ),
    Limitation.HISTORY_TOO_SHORT: "There are too few comparable days to show a repeated pattern.",
    Limitation.NOT_LOSS: "Fewer receptions do not prove packet loss or an outage.",
    Limitation.COVERAGE_DIFFERS: (
        "The connections worked for a different share of each period. Compare rates, not totals."
    ),
    Limitation.PERIOD_NOT_FINISHED: ("This period is not over, so later records can change it."),
    Limitation.OUTPUT_TRUNCATED: "Only the most relevant entries are listed.",
    Limitation.WEATHER_MODELED: (
        "Weather values describe a model's grid cell, not a sensor at the site."
    ),
    Limitation.WEATHER_MISSING: "Weather is not available for part of this time.",
    Limitation.WEATHER_PARTIAL: (
        "At least one weather value covers only some of the hours. Its own time and its number "
        "of samples say which part it describes."
    ),
    Limitation.WEATHER_NOT_CAUSE: "Weather at the same time does not show a cause.",
    Limitation.REANALYSIS_LATER: (
        "The weather history is not available yet for part of this time. It arrives some days "
        "later, and a forecast does not replace it."
    ),
    Limitation.REANALYSIS_MISSING: (
        "The weather history has no values for part of this time, and a forecast does not "
        "replace it."
    ),
    Limitation.WEATHER_SITE_FAR: (
        "At least one radio has no weather place near it for part of this time."
    ),
    Limitation.POSITION_UNKNOWN: "At least one radio has no usable position for this time.",
}


class Tool(StrEnum):
    SNAPSHOT = "get_mesh_snapshot"
    LINK_HISTORY = "get_link_history"
    COMPARE = "compare_periods"
    CHANGES = "get_change_events"
    PATTERNS = "get_activity_patterns"
    WEATHER = "get_weather_context"
    EVIDENCE = "get_evidence"


@dataclass(frozen=True)
class NamedItem:
    id: str
    name: str


@dataclass(frozen=True)
class AnalysisResult:
    tool: Tool
    method_version: int
    # The data position and the clock of the reads. All of them share one database snapshot.
    cursor: str
    cutoff: datetime
    fixture_mode: bool
    window: TimeRange
    baseline: TimeRange | None
    filters: WorkspaceFilters
    facts: tuple[Fact, ...] = ()
    series: tuple[Series, ...] = ()
    events: tuple[ChangeEvent, ...] = ()
    coverage: tuple[SourceCoverage, ...] = ()
    baseline_coverage: tuple[SourceCoverage, ...] = ()
    exclusions: tuple[Exclusion, ...] = ()
    limitations: tuple[Limitation, ...] = ()
    truncated: bool = False
    nodes: tuple[NamedItem, ...] = ()
    sources: tuple[NamedItem, ...] = ()
    sites: tuple[NamedItem, ...] = ()
    attributions: tuple[str, ...] = ()
    # The limitations in words. A caller never sets them.
    limitation_notes: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            len(self.facts) > MAX_FACTS
            or len(self.series) > MAX_SERIES
            or sum(len(series.points) for series in self.series) > MAX_POINTS * MAX_SERIES
            or len(self.events) > MAX_EVENTS
            or len(self.exclusions) > MAX_EXCLUSIONS
        ):
            raise ValueError("an analysis result exceeds its size limit")
        ids = [item.id for item in (*self.facts, *self.series, *self.events)]
        if len(set(ids)) != len(ids):
            raise ValueError("evidence IDs must be unique")
        object.__setattr__(
            self, "limitation_notes", tuple(LIMITATION_TEXT[item] for item in self.limitations)
        )


def content_id(prefix: str, *parts: object) -> str:
    """Name a value by what it describes. Equal content always gives the same ID."""
    text = json.dumps([METHOD_VERSION, *parts], default=_plain, sort_keys=True)
    return prefix + hashlib.sha256(text.encode()).hexdigest()[:16]


def _plain(value: object) -> object:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (Subject, TimeRange, WeatherOrigin)):
        return asdict(value)
    raise TypeError("this value cannot name evidence")


def fact(
    metric: Metric,
    value: float,
    window: TimeRange,
    subject: Subject,
    *,
    samples: int,
    derivation: str,
    denominator: int | None = None,
    spread: tuple[float, float] | None = None,
    parents: Iterable[Fact] = (),
    basis: Basis = "observed",
    weather: WeatherOrigin | None = None,
    slot: str | None = None,
) -> Fact:
    origins = tuple(parent.id for parent in parents)
    return Fact(
        content_id(
            "f",
            metric,
            value,
            window,
            subject,
            samples,
            denominator,
            derivation,
            spread,
            origins,
            weather,
            slot,
        ),
        metric,
        value,
        METRICS[metric].unit,
        subject,
        window,
        samples,
        denominator,
        basis,
        derivation,
        spread,
        origins,
        weather,
        slot,
    )


def series(
    metric: Metric,
    points: Iterable[Point],
    subject: Subject,
    *,
    derivation: str,
    basis: Basis = "observed",
    weather: WeatherOrigin | None = None,
) -> Series:
    listed = tuple(points)
    return Series(
        content_id(
            "s",
            metric,
            subject,
            [[point.since, point.until, point.value, point.sample_count] for point in listed],
            derivation,
            weather,
        ),
        metric,
        METRICS[metric].unit,
        subject,
        basis,
        listed,
        derivation,
        weather,
    )


def change(
    kind: ChangeKind,
    at: datetime,
    subject: Subject,
    *,
    until: datetime | None = None,
    before: str | None = None,
    after: str | None = None,
    amount: float | None = None,
    unit: Unit | None = None,
) -> ChangeEvent:
    return ChangeEvent(
        content_id("c", kind, at, until, subject, before, after, amount),
        kind,
        at,
        until,
        subject,
        before,
        after,
        amount,
        unit,
    )


# Requests


@dataclass(frozen=True)
class AnalysisScope:
    """What a calculation covers: the usual selectors, and one window of at most 31 days."""

    window: TimeRange | None = None
    filters: WorkspaceFilters = field(default_factory=WorkspaceFilters)
    # The present of an earlier moment, for the later steps of one run.
    cutoff: datetime | None = None

    def __post_init__(self) -> None:
        if self.window is not None:
            require_window(self.window)


def require_window(window: TimeRange) -> None:
    try:
        WorkspaceQuery(range=window)
    except ValueError as error:
        raise AnalysisError("invalid_time_range") from error


@dataclass(frozen=True)
class LinkRequest:
    scope: AnalysisScope
    transmitter: str
    receiver: str
    # Evidence in the other direction is a separate series. It never fills a gap.
    both_directions: bool = True

    def __post_init__(self) -> None:
        for value in (self.transmitter, self.receiver):
            if not 1 <= len(value) <= 120:
                raise AnalysisError("invalid_link")
        if self.transmitter == self.receiver:
            raise AnalysisError("invalid_link")


@dataclass(frozen=True)
class ComparisonRequest:
    scope: AnalysisScope
    # It ends before the window starts. Without one, it is the equal period just before.
    baseline: TimeRange | None = None

    def __post_init__(self) -> None:
        if self.baseline is None:
            return
        require_window(self.baseline)
        window = self.scope.window
        if window is None:
            raise AnalysisError("invalid_time_range")
        if self.baseline.until > window.since:
            raise AnalysisError("invalid_baseline")


type Cycle = Literal["day", "week"]
_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def cycle_slot(place: int, cycle: Cycle) -> str:
    """Name one hour of a repeated day or week. It has no date."""
    hour = f"{place % 24:02d}:00"
    return hour if cycle == "day" else f"{_WEEKDAYS[place // 24]} {hour}"


@dataclass(frozen=True)
class PatternRequest:
    scope: AnalysisScope
    cycle: Cycle = "day"
    time_zone: str = "UTC"


def pin_window(
    window: TimeRange | None, clock: datetime, default: timedelta, floor: datetime | None = None
) -> TimeRange:
    """Fix the window at the cutoff. Nothing after the cutoff can enter a result.

    Only a default window avoids retired detail by itself. A caller who asks for that time
    is told that it is gone.
    """
    require_utc(clock)
    if window is None:
        since = clock - default
        return TimeRange(since if floor is None or floor < since else floor, clock)
    if window.since >= clock:
        raise AnalysisError("window_after_cutoff")
    return window if window.until <= clock else TimeRange(window.since, clock)
