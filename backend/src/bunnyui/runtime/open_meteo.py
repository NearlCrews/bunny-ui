"""The three calls to Open-Meteo that BunnyUI makes, and no others.

One reads a single run of the ECMWF IFS forecast, which states its exact issue time. The other
one reads the ERA5 reanalysis. Such a request contains a rounded place and a time, no key, and
nothing about the mesh. The third call finds a town. It contains the words that a person typed,
and only when that person asks for it. Checked with real answers for a place in the open ocean
on December 26, 2026, for the name of a large city on December 27, 2026, and against:
https://open-meteo.com/en/docs/single-runs-api
https://open-meteo.com/en/docs/historical-weather-api
https://open-meteo.com/en/docs/geocoding-api
https://github.com/open-meteo/open-meteo/blob/main/Sources/App/Helper/ForecastapiQuery.swift
"""

import math
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from typing import Any, cast
from urllib.parse import urlencode

from bunnyui.domain.analysis import Metric
from bunnyui.domain.observations import utc_now
from bunnyui.domain.weather import (
    DAY,
    HOUR,
    RATE_LIMITED,
    VALID,
    Batch,
    Fetch,
    Place,
    Product,
    WeatherError,
    cell_name,
)
from bunnyui.domain.weather_towns import MAX_TOWNS, Town, town_label
from bunnyui.runtime.outbound_http import HttpAnswer, json_object, open_once

PROVIDER = "Open-Meteo"
FORECAST_URL = "https://single-runs-api.open-meteo.com/v1/forecast"
REANALYSIS_URL = "https://archive-api.open-meteo.com/v1/archive"
TOWN_URL = "https://geocoding-api.open-meteo.com/v1/search"
MODELS: Mapping[Product, tuple[str, str]] = {
    Product.FORECAST: ("ecmwf_ifs", "ECMWF IFS"),
    Product.REANALYSIS: ("era5", "ERA5"),
}
SECONDS = 30.0
MAX_ANSWER = 512 * 1024
# A person waits for a town. Its answer can list every postal code of a city.
TOWN_SECONDS = 10.0
MAX_TOWN_ANSWER = 256 * 1024
# The name and the unit of each value. An answer in another unit is refused, not converted.
VARIABLES: Mapping[Metric, tuple[str, str]] = {
    Metric.TEMPERATURE: ("temperature_2m", "°C"),
    Metric.HUMIDITY: ("relative_humidity_2m", "%"),
    Metric.PRESSURE: ("surface_pressure", "hPa"),
    Metric.WIND_SPEED: ("wind_speed_10m", "m/s"),
    Metric.WIND_GUST: ("wind_gusts_10m", "m/s"),
    Metric.PRECIPITATION: ("precipitation", "mm"),
    Metric.SOLAR_RADIATION: ("shortwave_radiation", "W/m²"),
}
# ERA5 has no hourly gusts here, so their absence is not an error.
_ABSENT = {Product.REANALYSIS: {Metric.WIND_GUST}, Product.FORECAST: set[Metric]()}
_REASONS: Mapping[int, str] = {
    400: "weather_request_refused",
    403: "weather_request_refused",
    404: "weather_request_refused",
    429: RATE_LIMITED,
}
# The provider answers with status 400 to a run that it has not published, too.
_RUN_MISSING = "The requested model run is not available"

type Get = Callable[[str], HttpAnswer]


def get(url: str) -> HttpAnswer:
    return _open(url, SECONDS, MAX_ANSWER)


def get_towns(url: str) -> HttpAnswer:
    return _open(url, TOWN_SECONDS, MAX_TOWN_ANSWER)


def _open(url: str, seconds: float, limit: int) -> HttpAnswer:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "bunny-ui"})
        return open_once(request, seconds, limit)
    except urllib.error.URLError, OSError, HTTPException, ValueError:
        raise WeatherError("weather_unreachable") from None


class OpenMeteo:
    def __init__(self, get: Get = get, clock: Callable[[], datetime] = utc_now) -> None:
        self._get, self._clock = get, clock

    def fetch(self, place: Place, wanted: Fetch) -> Batch:
        metrics = [name for name in VARIABLES if name not in _ABSENT[wanted.product]]
        answer = _accepted(self._get(_url(place, wanted, metrics)), self._clock())
        return _batch(json_object(answer.body), wanted, metrics, self._clock())


class OpenMeteoTowns:
    def __init__(self, get: Get = get_towns, clock: Callable[[], datetime] = utc_now) -> None:
        self._get, self._clock = get, clock

    def find(self, words: str) -> tuple[Town, ...]:
        query = {"name": words, "count": str(MAX_TOWNS), "language": "en", "format": "json"}
        answer = _accepted(self._get(f"{TOWN_URL}?{urlencode(query)}"), self._clock())
        return _towns(json_object(answer.body))


def _accepted(answer: HttpAnswer, now: datetime) -> HttpAnswer:
    if answer.status != 200:
        raise WeatherError(_refusal(answer), _wait(answer.retry_after, now))
    return answer


def _refusal(answer: HttpAnswer) -> str:
    if answer.status == 400:
        reason: object = json_object(answer.body).get("reason")
        if isinstance(reason, str) and reason.startswith(_RUN_MISSING):
            return "weather_not_ready"
    return _REASONS.get(answer.status, "weather_unavailable")


def _wait(value: str | None, now: datetime) -> timedelta | None:
    """Read a number of seconds or a date. Anything else says nothing about the time."""
    if value is None:
        return None
    try:
        if value.strip().isdecimal():
            return timedelta(seconds=int(value))
        at = parsedate_to_datetime(value)
        return (at if at.tzinfo is not None else at.replace(tzinfo=UTC)) - now
    except ValueError, OverflowError:
        return None


def _url(place: Place, wanted: Fetch, metrics: list[Metric]) -> str:
    # With a run, the provider refuses a first and a last hour. The answer starts at the run.
    period = (
        {
            "run": f"{wanted.since:%Y-%m-%dT%H:%M}",
            "forecast_hours": str((wanted.until - wanted.since) // HOUR),
        }
        if wanted.product is Product.FORECAST
        else {
            "start_date": f"{wanted.since:%Y-%m-%d}",
            "end_date": f"{wanted.until - HOUR:%Y-%m-%d}",
        }
    )
    query = {
        "latitude": f"{place.latitude:.1f}",
        "longitude": f"{place.longitude:.1f}",
        "models": MODELS[wanted.product][0],
        "hourly": ",".join(VARIABLES[name][0] for name in metrics),
        **period,
        "wind_speed_unit": "ms",
        "timeformat": "unixtime",
        "timezone": "GMT",
    }
    host = FORECAST_URL if wanted.product is Product.FORECAST else REANALYSIS_URL
    return f"{host}?{urlencode(query)}"


def _batch(
    body: Mapping[str, Any], wanted: Fetch, metrics: list[Metric], acquired_at: datetime
) -> Batch:
    """Check the complete answer. A wrong unit or a missing hour would falsify every fact."""
    try:
        hourly, units = body["hourly"], body["hourly_units"]
        cell = cell_name(_number(body["latitude"], 90), _number(body["longitude"], 180))
        hours = (wanted.until - wanted.since) // HOUR
        times = [wanted.since + index * HOUR for index in range(hours)]
        if units["time"] != "unixtime" or [_time(value) for value in hourly["time"]] != times:
            raise ValueError
        values: dict[Metric, tuple[float | None, ...]] = {}
        for metric in metrics:
            name, unit = VARIABLES[metric]
            listed = cast(list[object], hourly[name])
            if units[name] != unit or len(listed) != hours:
                raise ValueError
            values[metric] = tuple(_value(metric, value) for value in listed)
    except KeyError, TypeError, ValueError, OverflowError:
        raise WeatherError("weather_answer_invalid") from None
    complete = _complete_hours(values, wanted.product)
    if not complete:
        raise WeatherError("weather_not_ready")
    return Batch(
        wanted.product,
        PROVIDER,
        MODELS[wanted.product][1],
        cell,
        wanted.since if wanted.product is Product.FORECAST else None,
        acquired_at,
        wanted.since,
        {metric: listed[:complete] for metric, listed in values.items()},
    )


def _towns(body: Mapping[str, Any]) -> tuple[Town, ...]:
    """Leave out what cannot be used. An answer without a result has no list at all."""
    listed: object = body.get("results", [])
    if not body or "error" in body or not isinstance(listed, list):
        raise WeatherError("weather_answer_invalid")
    values = cast(list[object], listed)[:MAX_TOWNS]
    found = dict.fromkeys(town for value in values if (town := _town(value)) is not None)
    if values and not found:
        raise WeatherError("weather_answer_invalid")
    return tuple(found)


def _town(value: object) -> Town | None:
    if not isinstance(value, dict):
        return None
    fields = cast(dict[str, object], value)
    try:
        name = town_label(fields.get("name"))
        place = Place(_number(fields.get("latitude"), 90), _number(fields.get("longitude"), 180))
        region, country = town_label(fields.get("admin1")), town_label(fields.get("country"))
    except ValueError, OverflowError:
        return None
    return Town(name, region, country, place) if name is not None else None


def _complete_hours(values: Mapping[Metric, tuple[float | None, ...]], product: Product) -> int:
    """Drop the end that the provider has not calculated yet, so that it is asked for again.

    A day is finished when its last hour has any value. A single missing value in it stays
    missing, and the other values of that day are kept.
    """
    known = [
        any(value is not None for value in hour) for hour in zip(*values.values(), strict=True)
    ]
    if product is Product.FORECAST:
        return len(known) if any(known) else 0
    count = len(known)
    while count and not known[count - 1]:
        count -= DAY // HOUR
    return count if any(known[:count]) else 0


def _number(value: object, limit: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    if not math.isfinite(value) or abs(value) > limit:
        raise ValueError
    return float(value)


def _value(metric: Metric, value: object) -> float | None:
    if value is None:
        return None
    low, high = VALID[metric]
    number = _number(value, high if -low < high else -low)
    if not low <= number <= high:
        raise ValueError
    return number


def _time(value: object) -> datetime:
    if type(value) is not int:
        raise ValueError
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=value)
