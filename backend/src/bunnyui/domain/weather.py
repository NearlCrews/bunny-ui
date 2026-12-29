"""Weather of the grid cells near chosen sites: its products, its hours, and its joins.

A forecast and a reanalysis are different products, and neither one fills a gap of the other.
A value keeps its issue time and the time at which it was fetched, so that a view of an
earlier moment never contains what was unknown then.
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from itertools import groupby
from math import fsum
from statistics import median

from bunnyui.domain.analysis import (
    AnalysisError,
    AnalysisScope,
    Fact,
    Limitation,
    Metric,
    Point,
    Series,
    Subject,
    WeatherOrigin,
    fact,
    series,
)
from bunnyui.domain.analysis_changes import Coordinates, kilometers
from bunnyui.domain.analysis_series import DAY, HOUR, bucket_points
from bunnyui.domain.analysis_signal import middle_half
from bunnyui.domain.observations import require_utc
from bunnyui.domain.workspace import TimeRange

# One decimal place is about 11 km. The exact place of a site is never stored.
PLACE_DECIMALS = 1
MAX_SITES = 20
MAX_SITE_NAME = 60
# A site this near describes a node. The rounding of its place already moves it by up to 8 km.
NEAR_KM = 20.0
# A run is complete about six hours after its start.
FORECAST_DELAY, RUN_PERIOD, FORECAST_LENGTH = 7 * HOUR, 6 * HOUR, 72 * HOUR
FORECAST_BACKFILL = 7 * DAY
# The reanalysis appears about five days later.
REANALYSIS_DELAY, REANALYSIS_BACKFILL = 6 * DAY, 90 * DAY
MAX_FETCH_DAYS = 31
# A failed product is asked for again after this time, unless the provider names another one.
RETRY_AFTER = HOUR
SHORTEST_WAIT, LONGEST_WAIT = timedelta(minutes=1), DAY
RATE_LIMITED = "weather_rate_limited"
WEATHER_LIFETIME = timedelta(days=400)
# Shown beside the data. The screens link the name of the provider to its site.
ATTRIBUTIONS: Mapping[tuple[str, str], str] = {
    ("Open-Meteo", "forecast"): "Weather data by Open-Meteo.com, from the ECMWF IFS forecast.",
    ("Open-Meteo", "reanalysis"): (
        "Weather data by Open-Meteo.com, from the ERA5 reanalysis of the Copernicus Climate "
        "Change Service."
    ),
    ("Authored replay", "forecast"): "Fictional weather for the authored replay.",
    ("Authored replay", "reanalysis"): "Fictional weather for the authored replay.",
}
# How far a result looks ahead of its cutoff.
OUTLOOK = 48 * HOUR


class Product(StrEnum):
    FORECAST = "forecast"
    REANALYSIS = "reanalysis"


# These values describe the hour that ends at their time. The others describe one moment.
PRECEDING = frozenset({Metric.PRECIPITATION, Metric.WIND_GUST, Metric.SOLAR_RADIATION})
WEATHER_METRICS = (
    Metric.PRECIPITATION,
    Metric.WIND_GUST,
    Metric.TEMPERATURE,
    Metric.WIND_SPEED,
    Metric.HUMIDITY,
    Metric.PRESSURE,
    Metric.SOLAR_RADIATION,
)
# Physical limits of an hourly value. Anything outside of them is an error of the provider.
VALID: Mapping[Metric, tuple[float, float]] = {
    Metric.PRECIPITATION: (0, 500),
    Metric.WIND_GUST: (0, 150),
    Metric.TEMPERATURE: (-100, 70),
    Metric.WIND_SPEED: (0, 150),
    Metric.HUMIDITY: (0, 100),
    Metric.PRESSURE: (400, 1100),
    Metric.SOLAR_RADIATION: (0, 1500),
}


class WeatherError(Exception):
    """A request to the provider failed. The code is stable and contains no place."""

    def __init__(self, code: str, retry_after: timedelta | None = None) -> None:
        super().__init__(code)
        self.code = code
        # How long the provider asks to wait, if it says so.
        self.retry_after = retry_after


# Sites and what the provider returned for them


@dataclass(frozen=True)
class Place:
    """The only coordinates that a provider receives. They are always rounded."""

    latitude: float
    longitude: float

    def __post_init__(self) -> None:
        if not -90 <= self.latitude <= 90 or not -180 <= self.longitude <= 180:
            raise AnalysisError("invalid_place")
        for name in ("latitude", "longitude"):
            # Adding zero turns a negative zero into zero.
            object.__setattr__(self, name, round(getattr(self, name), PLACE_DECIMALS) + 0.0)


@dataclass(frozen=True)
class WeatherSite:
    id: str
    name: str
    place: Place
    revision: int
    created_at: datetime
    # The last request for this site, and why it failed, if it did.
    checked_at: datetime | None = None
    code: str | None = None


@dataclass(frozen=True)
class WeatherSettings:
    revision: int = 0
    enabled: bool = False


@dataclass(frozen=True)
class SiteStatus:
    """A site with the hours that are stored for it."""

    site: WeatherSite
    forecast_issued_at: datetime | None = None
    forecast_until: datetime | None = None
    reanalysis_since: datetime | None = None
    reanalysis_until: datetime | None = None


@dataclass(frozen=True)
class WeatherState:
    settings: WeatherSettings
    sites: tuple[SiteStatus, ...]
    fixture_mode: bool
    # Why nothing is fetched at this time although weather is on.
    paused: str | None = None


def site_name(value: str) -> str:
    name = " ".join(value.split())
    if not 1 <= len(name) <= MAX_SITE_NAME or not name.isprintable():
        raise AnalysisError("invalid_site_name")
    return name


@dataclass(frozen=True)
class Batch:
    """The hourly values of one answer. It is stored once and never changed."""

    product: Product
    provider: str
    model: str
    # The center of the grid cell that the provider used.
    cell: str
    # Unset for a product without a stated run time.
    issued_at: datetime | None
    acquired_at: datetime
    since: datetime
    # One value for each hour from `since`, at the provider's own times.
    values: Mapping[Metric, tuple[float | None, ...]]

    def __post_init__(self) -> None:
        for time in (self.acquired_at, self.since, *([self.issued_at] if self.issued_at else [])):
            require_utc(time)
        if self.since != self.since.replace(minute=0, second=0, microsecond=0):
            raise ValueError("weather hours start on the hour")
        if (self.product is Product.FORECAST) != (self.issued_at is not None):
            raise ValueError("exactly a forecast has an issue time")
        lengths = {len(listed) for listed in self.values.values()}
        if len(lengths) != 1 or not self.values.keys() <= set(WEATHER_METRICS) or 0 in lengths:
            raise ValueError("each metric needs one value for each hour")

    @property
    def hours(self) -> int:
        return len(next(iter(self.values.values())))

    @property
    def until(self) -> datetime:
        return self.since + self.hours * HOUR


# What to fetch next


@dataclass(frozen=True)
class Fetch:
    product: Product
    # The run of a forecast, or the first day of a reanalysis.
    since: datetime
    until: datetime


@dataclass(frozen=True)
class Claim:
    """One request that this process alone makes, with the only place that it contains."""

    site_id: str
    place: Place
    fetch: Fetch


def retry_at(now: datetime, wait: timedelta | None) -> datetime:
    """Follow the provider's wish within bounds, so that no answer can stop weather for good."""
    return now + (RETRY_AFTER if wait is None else min(max(wait, SHORTEST_WAIT), LONGEST_WAIT))


def due(
    issued: Collection[datetime], days: Collection[datetime], now: datetime
) -> tuple[Fetch, ...]:
    """Name at most one missing answer of each product, the most useful one first."""
    found: list[Fetch] = []
    run = _missing_run(issued, now)
    if run is not None:
        found.append(Fetch(Product.FORECAST, run, run + FORECAST_LENGTH))
    span = _missing_days(days, now)
    if span is not None:
        found.append(Fetch(Product.REANALYSIS, span.since, span.until))
    return tuple(found)


def _missing_run(issued: Collection[datetime], now: datetime) -> datetime | None:
    ready = now - FORECAST_DELAY
    latest = _midnight(ready) + (ready - _midnight(ready)) // RUN_PERIOD * RUN_PERIOD
    if latest not in issued:
        return latest
    # One run of each recent day closes the time before the site existed, and after a stop.
    covered = {_midnight(run) for run in issued}
    day = _midnight(latest) - DAY
    while day >= now - FORECAST_BACKFILL:
        if day not in covered:
            return day
        day -= DAY
    return None


def _missing_days(days: Collection[datetime], now: datetime) -> TimeRange | None:
    """Find the longest run of missing days, and the latest one of equal runs.

    A day that the provider never fills is a short run, so it cannot hold up the others.
    """
    last, first = _last_day(now), _midnight(now - REANALYSIS_BACKFILL)
    runs: list[TimeRange] = []
    day = last
    while day >= first:
        if day not in days:
            if runs and runs[-1].since == day + DAY and _days(runs[-1]) < MAX_FETCH_DAYS:
                runs[-1] = TimeRange(day, runs[-1].until)
            else:
                runs.append(TimeRange(day, day + DAY))
        day -= DAY
    return max(runs, key=_days, default=None)


def _last_day(now: datetime) -> datetime:
    """Return the last day whose reanalysis this installation asks for."""
    return _midnight(now - REANALYSIS_DELAY)


def _days(span: TimeRange) -> int:
    return (span.until - span.since) // DAY


def known_parts(batch: Batch) -> tuple[Batch, ...]:
    """Cut a reanalysis at its days without any value, so that they can be asked for again."""
    if batch.product is not Product.REANALYSIS:
        return (batch,)
    size = DAY // HOUR
    starts = range(0, batch.hours, size)
    filled = [
        any(
            value is not None
            for listed in batch.values.values()
            for value in listed[at : at + size]
        )
        for at in starts
    ]
    parts: list[Batch] = []
    for known, group in groupby(zip(starts, filled, strict=True), key=lambda item: item[1]):
        if known:
            places = [at for at, _ in group]
            low, high = places[0], places[-1] + size
            values = {metric: listed[low:high] for metric, listed in batch.values.items()}
            parts.append(replace(batch, since=batch.since + low * HOUR, values=values))
    return tuple(parts)


def _midnight(value: datetime) -> datetime:
    return value.replace(hour=0, minute=0, second=0, microsecond=0)


# Which site describes a node, and when


@dataclass(frozen=True)
class WeatherRequest:
    """Weather for one site, for a node, for both ends of a link, or for every site."""

    scope: AnalysisScope
    site: str | None = None
    transmitter: str | None = None
    receiver: str | None = None

    def __post_init__(self) -> None:
        if (self.transmitter is None) != (self.receiver is None) or (
            self.transmitter is not None and self.transmitter == self.receiver
        ):
            raise AnalysisError("invalid_link")
        if self.site is not None and (
            self.transmitter is not None or self.scope.filters.node is not None
        ):
            raise AnalysisError("invalid_request")

    @property
    def nodes(self) -> tuple[str, ...]:
        if self.transmitter is not None and self.receiver is not None:
            return self.transmitter, self.receiver
        node = self.scope.filters.node
        return (node,) if node is not None else ()


@dataclass(frozen=True)
class Spot:
    """Where a node was, as exactly as it reported. It is only compared with the sites."""

    latitude: float
    longitude: float


@dataclass(frozen=True)
class Whereabouts:
    """The place of a node from this time on, or None while it is unknown."""

    since: datetime
    spot: Spot | None


def spells(
    places: Sequence[Whereabouts], window: TimeRange
) -> Iterable[tuple[TimeRange, Spot | None]]:
    """Cut a window at each change of a place. The first place holds from the window's start."""
    edges = [min(max(place.since, window.since), window.until) for place in places]
    for place, since, until in zip(places, edges, (*edges[1:], window.until), strict=True):
        if since < until:
            yield TimeRange(since, until), place.spot


def nearest(place: Coordinates, sites: Iterable[WeatherSite]) -> WeatherSite | None:
    distances = ((kilometers(place, site.place), site.id, site) for site in sites)
    found = min(distances, default=None, key=lambda item: item[:2])
    return found[2] if found is not None and found[0] <= NEAR_KM else None


@dataclass(frozen=True)
class Stay:
    """A time in which one site describes the subject."""

    subject: Subject
    window: TimeRange


def stays(
    node: str,
    parts: Iterable[tuple[TimeRange, Coordinates | None]],
    sites: Sequence[WeatherSite],
) -> tuple[tuple[Stay, ...], tuple[Limitation, ...]]:
    """Follow a node from site to site. Without a known place it has no weather.

    The hour in which the site changes belongs to neither place, so it has no weather either.
    """
    found: list[Stay] = []
    limits: list[Limitation] = []
    for window, place in parts:
        if place is None:
            limits.append(Limitation.POSITION_UNKNOWN)
            continue
        site = nearest(place, sites)
        if site is None:
            limits.append(Limitation.WEATHER_SITE_FAR)
            continue
        subject = Subject(node_id=node, site_id=site.id)
        if found and found[-1].subject == subject and found[-1].window.until == window.since:
            found[-1] = replace(found[-1], window=TimeRange(found[-1].window.since, window.until))
        else:
            found.append(Stay(subject, window))
    if any(stay.window.since != _ceil_hour(stay.window.since) for stay in found[1:]):
        limits.append(Limitation.WEATHER_MISSING)
    return tuple(found), tuple(dict.fromkeys(limits))


# Facts


@dataclass(frozen=True)
class Hourly:
    """One value with the time that it describes."""

    since: datetime
    value: float
    batch: Batch


RULES: Mapping[Metric, str] = {
    Metric.PRECIPITATION: "Sum of the hourly amounts.",
    Metric.WIND_GUST: "Highest of the hourly gusts.",
    Metric.TEMPERATURE: "Median of the hourly values.",
    Metric.TEMPERATURE_LOW: "Lowest of the hourly values.",
    Metric.WIND_SPEED: "Median of the hourly values.",
    Metric.HUMIDITY: "Median of the hourly values.",
    Metric.PRESSURE: "Median of the hourly values.",
    Metric.SOLAR_RADIATION: "Average of the hourly averages, with the night.",
}
_BASIS_RULE: Mapping[Product, str] = {
    Product.FORECAST: "Each hour uses the last stored forecast that was issued before it.",
    Product.REANALYSIS: "The values come from a reanalysis, which is calculated days later.",
}
_WITH_MEDIAN = frozenset({Metric.TEMPERATURE, Metric.WIND_SPEED, Metric.HUMIDITY, Metric.PRESSURE})


def hourly(
    batches: Iterable[Batch], product: Product, metric: Metric, window: TimeRange, cutoff: datetime
) -> tuple[Hourly, ...]:
    """Choose one value for each full hour in a window, from what was known at the cutoff."""
    chosen: dict[datetime, Hourly] = {}
    for batch in sorted(
        (item for item in batches if item.product is product and item.acquired_at <= cutoff),
        key=lambda item: (item.issued_at or item.acquired_at, item.acquired_at),
    ):
        for index, value in enumerate(batch.values.get(metric, ())):
            since = batch.since + (index - (metric in PRECEDING)) * HOUR
            if value is None or since < window.since or since + HOUR > window.until:
                continue
            if batch.issued_at is not None and batch.issued_at > since:
                continue
            # A later run replaces an earlier one only for the hours after its own start. For a
            # reanalysis, the first answer stays, because a later one describes no new hour.
            if product is Product.FORECAST or since not in chosen:
                chosen[since] = Hourly(since, value, batch)
    return tuple(chosen[since] for since in sorted(chosen))


def _by_origin(values: Iterable[Hourly]) -> Iterable[tuple[Hourly, ...]]:
    """Separate the values when the provider, its model, or its grid cell changes."""
    for _, group in groupby(
        values, key=lambda item: (item.batch.provider, item.batch.model, item.batch.cell)
    ):
        yield tuple(group)


def _origin(values: Sequence[Hourly]) -> WeatherOrigin:
    batches = [item.batch for item in values]
    issued = [batch.issued_at for batch in batches if batch.issued_at is not None]
    first = batches[0]
    return WeatherOrigin(
        first.provider,
        first.product.value,
        first.model,
        first.cell,
        min(issued, default=None),
        max(batch.acquired_at for batch in batches),
        max(issued, default=None),
    )


def _summary(metric: Metric, values: Sequence[float]) -> float:
    if metric is Metric.PRECIPITATION:
        found = fsum(values)
    elif metric is Metric.WIND_GUST:
        found = max(values)
    elif metric is Metric.TEMPERATURE_LOW:
        found = min(values)
    elif metric is Metric.SOLAR_RADIATION:
        found = fsum(values) / len(values)
    else:
        found = median(values)
    return round(found, 0 if metric in {Metric.SOLAR_RADIATION, Metric.HUMIDITY} else 1)


def weather_facts(
    batches: Iterable[Batch], stay: Stay, product: Product, cutoff: datetime
) -> tuple[Fact, ...]:
    """Summarize each metric of one product. A product without this metric has no fact.

    A fact describes the time from its first to its last known hour, and not the whole stay.
    """
    listed = tuple(batches)
    found: list[Fact] = []
    for metric in WEATHER_METRICS:
        shown = (metric, Metric.TEMPERATURE_LOW) if metric is Metric.TEMPERATURE else (metric,)
        for values in _by_origin(hourly(listed, product, metric, stay.window, cutoff)):
            numbers = [item.value for item in values]
            known = TimeRange(values[0].since, values[-1].since + HOUR)
            hours = (known.until - known.since) // HOUR
            gaps = (
                f" {len(values)} of these {hours} hours are known." if len(values) < hours else ""
            )
            found.extend(
                fact(
                    name,
                    _summary(name, numbers),
                    known,
                    stay.subject,
                    samples=len(values),
                    derivation=f"{RULES[name]} {_BASIS_RULE[product]}{gaps}",
                    spread=middle_half(numbers) if name in _WITH_MEDIAN else None,
                    basis=product.value,
                    weather=_origin(values),
                )
                for name in shown
            )
    return tuple(found)


def weather_series(
    batches: Iterable[Batch],
    stay: Stay,
    product: Product,
    metric: Metric,
    window: TimeRange,
    cutoff: datetime,
) -> tuple[Series, ...]:
    """Place the values on the time axis of the signal, so that both can be compared.

    An amount of only a part of a period would look like the amount of all of it, so it has no
    value here. The facts contain it, with its own time.
    """
    found: list[Series] = []
    for values in _by_origin(hourly(batches, product, metric, stay.window, cutoff)):
        points = bucket_points(
            window,
            {item.since: [item.value] for item in values},
            lambda listed: _summary(metric, listed),
        )
        if metric is Metric.PRECIPITATION:
            points = tuple(
                point
                if point.sample_count == _full_hours(point, window)
                else replace(point, value=None)
                for point in points
            )
        if any(point.value is not None for point in points):
            found.append(
                series(
                    metric,
                    points,
                    stay.subject,
                    derivation=f"{RULES[metric]} {_BASIS_RULE[product]}",
                    basis=product.value,
                    weather=_origin(values),
                )
            )
    return tuple(found)


def _full_hours(point: Point, window: TimeRange) -> int:
    since = _ceil_hour(max(point.since, window.since))
    return max((min(point.until, window.until) - since) // HOUR, 0)


def missing_weather(
    batches: Iterable[Batch], stay: Stay, cutoff: datetime
) -> tuple[Limitation, ...]:
    """Say which hours have no value: none at all, none of one metric, or only a forecast."""
    listed = tuple(item for item in batches if item.acquired_at <= cutoff)
    first = _ceil_hour(stay.window.since)
    expected = [first + index * HOUR for index in range((stay.window.until - first) // HOUR)]
    known: dict[Product, set[datetime]] = {}
    partial = False
    for product in Product:
        hours = [
            {item.since for item in hourly(listed, product, metric, stay.window, cutoff)}
            for metric in dict.fromkeys(
                metric for item in listed if item.product is product for metric in item.values
            )
        ]
        known[product] = set[datetime]().union(*hours)
        partial = partial or any(len(found) < len(expected) for found in hours if known[product])
    limits: list[Limitation] = []
    if not expected or len(known[Product.FORECAST] | known[Product.REANALYSIS]) < len(expected):
        limits.append(Limitation.WEATHER_MISSING)
    if partial:
        limits.append(Limitation.WEATHER_PARTIAL)
    settled = _last_day(cutoff) + DAY
    missing = [hour for hour in expected if hour not in known[Product.REANALYSIS]]
    if any(hour >= settled for hour in missing):
        limits.append(Limitation.REANALYSIS_LATER)
    if any(hour < settled for hour in missing):
        limits.append(Limitation.REANALYSIS_MISSING)
    return tuple(limits)


def outlook(cutoff: datetime) -> TimeRange:
    """Return the next full hours, which only a forecast can describe."""
    since = _ceil_hour(cutoff)
    return TimeRange(since, since + OUTLOOK)


def attributions(origins: Iterable[WeatherOrigin]) -> tuple[str, ...]:
    """Name each provider whose data is shown, as its license asks."""
    return tuple(
        sorted(
            {
                ATTRIBUTIONS[origin.provider, origin.product]
                for origin in origins
                if (origin.provider, origin.product) in ATTRIBUTIONS
            }
        )
    )


def _ceil_hour(value: datetime) -> datetime:
    start = value.replace(minute=0, second=0, microsecond=0)
    return start if start == value else start + HOUR


def cell_name(latitude: float, longitude: float) -> str:
    return f"{latitude + 0.0:.2f}, {longitude + 0.0:.2f}"
