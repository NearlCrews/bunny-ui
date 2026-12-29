"""Weather without a database: requests, authored answers, valid hours, and moving nodes.

Every place and every value here is fictional, and no test reaches a real host. The exception is
`open_meteo_answers.json`: real answers for a place in the open Atlantic Ocean.
"""

import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from bunnyui.domain.analysis import AnalysisError, Limitation, Metric, Subject
from bunnyui.domain.weather import (
    DAY,
    HOUR,
    MAX_SITES,
    Batch,
    Fetch,
    Place,
    Product,
    Spot,
    Stay,
    WeatherError,
    WeatherSite,
    Whereabouts,
    due,
    hourly,
    known_parts,
    missing_weather,
    nearest,
    retry_at,
    spells,
    stays,
    weather_facts,
    weather_series,
)
from bunnyui.domain.workspace import TimeRange
from bunnyui.runtime import open_meteo
from bunnyui.runtime.open_meteo import OpenMeteo
from bunnyui.runtime.outbound_http import HttpAnswer

START = datetime(2026, 8, 3, tzinfo=UTC)
NOW = START + timedelta(days=20, hours=9, minutes=30)
# A fictional place in the open ocean.
PLACE = Place(-47.94, -123.06)
RUN = Fetch(Product.FORECAST, START, START + 72 * HOUR)
DAYS = Fetch(Product.REANALYSIS, START, START + 2 * DAY)
RECORDED = json.loads((Path(__file__).parent / "open_meteo_answers.json").read_text())["answers"]
ATLANTIC = Place(30.0, -40.0)


def body(wanted: Fetch, **changes: Any) -> dict[str, Any]:
    """Write an answer in the documented form, with a different value in each hour."""
    count = (wanted.until - wanted.since) // HOUR
    hourly: dict[str, Any] = {
        "time": [int((wanted.since + index * HOUR).timestamp()) for index in range(count)],
        "temperature_2m": [index / 10 for index in range(count)],
        "relative_humidity_2m": [80] * count,
        "surface_pressure": [1001.5] * count,
        "wind_speed_10m": [4.2] * count,
        "precipitation": [None, *([0.5] * (count - 1))],
        "shortwave_radiation": [120.0] * count,
    }
    units = {
        "time": "unixtime",
        "temperature_2m": "°C",
        "relative_humidity_2m": "%",
        "surface_pressure": "hPa",
        "wind_speed_10m": "m/s",
        "precipitation": "mm",
        "shortwave_radiation": "W/m²",
    }
    if wanted.product is Product.FORECAST:
        hourly["wind_gusts_10m"], units["wind_gusts_10m"] = [9.0] * count, "m/s"
    found = {"latitude": -47.9, "longitude": -123.125, "elevation": 0.0}
    return {**found, "hourly": hourly, "hourly_units": units, **changes}


@dataclass
class Host:
    value: object = None
    status: int = 200
    seen: list[str] = field(default_factory=list[str])

    def __call__(self, url: str) -> HttpAnswer:
        self.seen.append(url)
        return HttpAnswer(self.status, json.dumps(self.value).encode())


def fetch(value: object, wanted: Fetch = RUN, status: int = 200) -> Batch:
    return OpenMeteo(Host(value, status), lambda: NOW).fetch(PLACE, wanted)


def refusal(value: object, wanted: Fetch = RUN, status: int = 200) -> str:
    with pytest.raises(WeatherError) as error:
        fetch(value, wanted, status)
    return error.value.code


@pytest.mark.parametrize(
    ("wanted", "host", "period"),
    [
        (
            RUN,
            "single-runs-api.open-meteo.com",
            {
                "models": "ecmwf_ifs",
                "run": "2026-08-03T00:00",
                "forecast_hours": "72",
            },
        ),
        (
            DAYS,
            "archive-api.open-meteo.com",
            {"models": "era5", "start_date": "2026-08-03", "end_date": "2026-08-04"},
        ),
    ],
)
def test_a_request_contains_a_rounded_place_a_time_and_nothing_else(
    wanted: Fetch, host: str, period: dict[str, str]
) -> None:
    provider = Host(body(wanted))
    OpenMeteo(provider, lambda: NOW).fetch(Place(-47.9412345, -123.0612345), wanted)
    url = urlsplit(provider.seen[0])
    assert (url.scheme, url.netloc) == ("https", host)
    sent = {name: value for name, [value] in parse_qs(url.query).items()}
    variables = sent.pop("hourly").split(",")
    assert ("wind_gusts_10m" in variables) == (wanted.product is Product.FORECAST)
    assert sent == {
        "latitude": "-47.9",
        "longitude": "-123.1",
        "wind_speed_unit": "ms",
        "timeformat": "unixtime",
        "timezone": "GMT",
        **period,
    }


def test_an_answer_keeps_its_product_model_cell_and_times() -> None:
    forecast, history = fetch(body(RUN)), fetch(body(DAYS), DAYS)
    assert (forecast.provider, forecast.model, forecast.cell) == (
        "Open-Meteo",
        "ECMWF IFS",
        "-47.90, -123.12",
    )
    assert (forecast.issued_at, forecast.acquired_at) == (START, NOW)
    assert (history.model, history.issued_at, history.until) == ("ERA5", None, START + 2 * DAY)
    assert Metric.WIND_GUST in forecast.values and Metric.WIND_GUST not in history.values
    assert forecast.values[Metric.PRECIPITATION][:2] == (None, 0.5)


def replay(name: str, wanted: Fetch) -> Batch:
    """Give BunnyUI a real answer, and require that it still sends the request that got it."""
    recorded = RECORDED[name]
    provider = Host(recorded["body"], recorded["status"])
    try:
        return OpenMeteo(provider, lambda: NOW).fetch(ATLANTIC, wanted)
    finally:
        assert provider.seen == [recorded["url"]]


def test_a_real_forecast_starts_at_its_run_and_has_every_hour() -> None:
    run = datetime(2026, 12, 25, 18, tzinfo=UTC)
    found = replay("forecast", Fetch(Product.FORECAST, run, run + 72 * HOUR))
    assert (found.issued_at, found.since, found.hours) == (run, run, 72)
    assert (found.model, found.cell) == ("ECMWF IFS", "29.98, -39.97")
    # The first hour of a run has no gusts, no precipitation, and no radiation.
    empty = {name for name, listed in found.values.items() if None in listed}
    assert empty == {Metric.WIND_GUST, Metric.PRECIPITATION, Metric.SOLAR_RADIATION}
    assert all(None not in listed[1:] for listed in found.values.values())


def test_real_recent_days_without_a_reanalysis_are_dropped() -> None:
    since = datetime(2026, 12, 19, tzinfo=UTC)
    found = replay("recent_days", Fetch(Product.REANALYSIS, since, since + 7 * DAY))
    assert (found.model, found.hours) == ("ERA5", 48)
    assert all(None not in listed for listed in found.values.values())


def test_a_real_answer_names_a_run_that_is_not_published() -> None:
    run = datetime(2026, 12, 26, tzinfo=UTC)
    with pytest.raises(WeatherError, match="weather_not_ready"):
        replay("unpublished_run", Fetch(Product.FORECAST, run, run + 72 * HOUR))


def test_a_run_together_with_a_first_hour_is_refused_by_the_provider() -> None:
    recorded = RECORDED["refused_parameter"]
    assert "start_hour" in recorded["url"]
    assert refusal(recorded["body"], status=recorded["status"]) == "weather_request_refused"


def broken(change: Callable[[dict[str, Any]], object]) -> dict[str, Any]:
    value = body(RUN)
    change(value)
    return value


@pytest.mark.parametrize(
    "value",
    [
        [],
        {},
        {"error": True, "reason": "fictional"},
        broken(lambda item: item["hourly_units"].update(wind_speed_10m="km/h")),
        broken(lambda item: item["hourly_units"].update(time="iso8601")),
        broken(lambda item: item["hourly"]["time"].pop()),
        broken(lambda item: item["hourly"]["time"].__setitem__(3, 0)),
        broken(lambda item: item["hourly"]["temperature_2m"].pop()),
        broken(lambda item: item["hourly"]["temperature_2m"].__setitem__(0, "4")),
        broken(lambda item: item["hourly"]["temperature_2m"].__setitem__(0, 281.0)),
        broken(lambda item: item["hourly"]["temperature_2m"].__setitem__(0, float("nan"))),
        broken(lambda item: item["hourly"]["precipitation"].__setitem__(1, -1)),
        broken(lambda item: item["hourly"].pop("wind_gusts_10m")),
        broken(lambda item: item.update(latitude=None)),
        broken(lambda item: item.update(longitude=float("inf"))),
    ],
)
def test_an_answer_with_another_unit_hour_or_type_is_refused(value: object) -> None:
    assert refusal(value) == "weather_answer_invalid"


def emptied(wanted: Fetch, since: int, until: int) -> dict[str, Any]:
    """Take every value out of some hours of an answer."""
    value = body(wanted)
    for name, listed in value["hourly"].items():
        if name != "time":
            listed[since:until] = [None] * (until - since)
    return value


def test_unfinished_days_are_dropped_and_asked_for_again() -> None:
    assert fetch(emptied(DAYS, 40, 48), DAYS).until == START + DAY
    assert refusal(emptied(DAYS, 0, 48), DAYS) == "weather_not_ready"
    assert refusal(emptied(RUN, 0, 72)) == "weather_not_ready"


def test_one_missing_value_does_not_discard_its_day() -> None:
    value = body(DAYS)
    value["hourly"]["temperature_2m"][47] = None
    found = fetch(value, DAYS)
    assert found.until == START + 2 * DAY
    assert found.values[Metric.TEMPERATURE][-2:] == (4.6, None)
    assert found.values[Metric.PRECIPITATION][-1] == 0.5


def test_a_day_without_any_value_can_be_asked_for_again() -> None:
    wanted = Fetch(Product.REANALYSIS, START, START + 4 * DAY)
    parts = known_parts(fetch(emptied(wanted, 24, 48), wanted))
    assert [(part.since, part.until) for part in parts] == [
        (START, START + DAY),
        (START + 2 * DAY, START + 4 * DAY),
    ]
    assert [part.values[Metric.TEMPERATURE][0] for part in parts] == [0.0, 4.8]
    whole = fetch(body(wanted), wanted)
    assert known_parts(whole) == (whole,)


@pytest.mark.parametrize(
    ("header", "wait"),
    [
        (None, None),
        ("120", timedelta(minutes=2)),
        ("Sun, 23 Aug 2026 11:30:00 GMT", 2 * HOUR),
        ("soon", None),
        ("9" * 30, None),
    ],
)
def test_the_provider_can_name_the_time_of_the_next_request(
    header: str | None, wait: timedelta | None
) -> None:
    provider = OpenMeteo(lambda _: HttpAnswer(429, b"", header), lambda: NOW)
    with pytest.raises(WeatherError) as error:
        provider.fetch(PLACE, RUN)
    assert (error.value.code, error.value.retry_after) == ("weather_rate_limited", wait)


def test_a_wait_has_bounds() -> None:
    waits = [None, timedelta(seconds=-5), 3 * HOUR, 400 * DAY]
    assert [retry_at(NOW, wait) - NOW for wait in waits] == [
        HOUR,
        timedelta(minutes=1),
        3 * HOUR,
        DAY,
    ]


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (301, "weather_unavailable"),
        (400, "weather_request_refused"),
        (429, "weather_rate_limited"),
        (500, "weather_unavailable"),
    ],
)
def test_a_refusal_has_a_stable_code(status: int, code: str) -> None:
    assert refusal({"error": True, "reason": "fictional text"}, status=status) == code


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (
            {
                "error": True,
                "reason": "The requested model run is not available. Model: fictional",
            },
            "weather_not_ready",
        ),
        (
            {"error": True, "reason": "Parameter 'start_hour' must not be set"},
            "weather_request_refused",
        ),
        ({"error": True, "reason": 4}, "weather_request_refused"),
        ({"error": True}, "weather_request_refused"),
        ([], "weather_request_refused"),
    ],
)
def test_a_run_that_is_not_published_is_not_a_refused_request(value: object, code: str) -> None:
    assert refusal(value, status=400) == code


def test_a_refusal_without_a_readable_text_keeps_its_code() -> None:
    provider = OpenMeteo(lambda _: HttpAnswer(400, b"<html>"), lambda: NOW)
    with pytest.raises(WeatherError, match="weather_request_refused"):
        provider.fetch(PLACE, RUN)


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[int, bytes], list[str]]]:
    seen: list[str] = []
    reply: dict[str, Any] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.path)
            self.send_response(reply["status"])
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            self.wfile.write(reply["body"])

        def log_message(self, format: str, *args: object) -> None:
            return

    host = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    host.daemon_threads = True
    Thread(target=host.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(open_meteo, "FORECAST_URL", f"http://127.0.0.1:{host.server_port}/v1")
    for name in ("http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)

    def answer(status: int, raw: bytes) -> list[str]:
        reply.update(status=status, body=raw)
        return seen

    try:
        yield answer
    finally:
        host.shutdown()
        host.server_close()


def test_the_connection_is_bounded_and_follows_no_redirect(
    server: Callable[[int, bytes], list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = OpenMeteo(clock=lambda: NOW)
    server(200, json.dumps(body(RUN)).encode())
    assert provider.fetch(PLACE, RUN).hours == 72
    seen = server(302, b"")
    with pytest.raises(WeatherError, match="weather_unavailable"):
        provider.fetch(PLACE, RUN)
    assert len(seen) == 2 and not any("elsewhere" in path for path in seen)
    server(200, b" " * (open_meteo.MAX_ANSWER + 1))
    with pytest.raises(WeatherError, match="weather_unreachable"):
        provider.fetch(PLACE, RUN)
    monkeypatch.setattr(open_meteo, "FORECAST_URL", "http://127.0.0.1:9/v1")
    with pytest.raises(WeatherError, match="weather_unreachable"):
        provider.fetch(PLACE, RUN)


# What is asked for next


def site(id: str = "one", place: Place = PLACE, **changes: Any) -> WeatherSite:
    return WeatherSite(id, id, place, 1, START, **changes)


def test_a_new_site_asks_for_the_latest_run_then_closes_recent_days() -> None:
    issued: set[datetime] = set()
    days: set[datetime] = set()
    asked: list[Fetch] = []
    while wanted := due(issued, days, NOW):
        assert len({item.product for item in wanted}) == len(wanted)
        asked.extend(wanted)
        for item in wanted:
            if item.product is Product.FORECAST:
                issued.add(item.since)
            else:
                count = (item.until - item.since) // DAY
                assert 1 <= count <= 31
                days.update(item.since + index * DAY for index in range(count))
    midnight = START + 20 * DAY
    # A run is complete about six hours after its start, so 06:00 is not ready at 09:30.
    runs = [item.since for item in asked if item.product is Product.FORECAST]
    assert runs == [midnight - index * DAY for index in range(7)]
    assert max(days) == midnight - 6 * DAY and min(days) == midnight - 90 * DAY
    assert len(days) == 85 and len(asked) == 7 + 3
    # The next run, and the next day, are due when they can exist.
    assert due(issued, days, NOW + 4 * HOUR) == (
        Fetch(Product.FORECAST, midnight + 6 * HOUR, midnight + 78 * HOUR),
    )
    # A day that the provider never fills does not hold up a longer gap before it.
    missing = midnight - 9 * DAY
    late = days - {missing} - {midnight - index * DAY for index in range(40, 45)}
    assert due(issued, late, NOW) == (
        Fetch(Product.REANALYSIS, midnight - 44 * DAY, midnight - 39 * DAY),
    )
    assert due(issued, days - {missing}, NOW) == (
        Fetch(Product.REANALYSIS, missing, missing + DAY),
    )


# Valid hours and what was known


def batch(
    since: float,
    values: dict[Metric, list[float | None]],
    *,
    issued: bool = True,
    acquired: float = 0,
    cell: str = "-47.90, -123.12",
) -> Batch:
    start = START + since * HOUR
    return Batch(
        Product.FORECAST if issued else Product.REANALYSIS,
        "Open-Meteo",
        "ECMWF IFS" if issued else "ERA5",
        cell,
        start if issued else None,
        START + acquired * HOUR,
        start,
        {metric: tuple(listed) for metric, listed in values.items()},
    )


def window(since: float, until: float) -> TimeRange:
    return TimeRange(START + since * HOUR, START + until * HOUR)


def read(batches: list[Batch], metric: Metric, cutoff: float = 1000) -> list[tuple[float, float]]:
    product = batches[0].product
    found = hourly(batches, product, metric, window(0, 24), START + cutoff * HOUR)
    return [((item.since - START) / HOUR, item.value) for item in found]


def test_an_amount_belongs_to_the_hour_before_its_time() -> None:
    found = batch(0, {Metric.PRECIPITATION: [9.0, 1.0, 2.0], Metric.TEMPERATURE: [5.0, 6.0, 7.0]})
    # The first amount describes the hour before the run, and the window does not contain it.
    assert read([found], Metric.PRECIPITATION) == [(0, 1.0), (1, 2.0)]
    assert read([found], Metric.TEMPERATURE) == [(0, 5.0), (1, 6.0), (2, 7.0)]


def test_a_later_forecast_never_enters_an_earlier_view() -> None:
    early = batch(0, {Metric.TEMPERATURE: [1.0] * 12}, acquired=7)
    late = batch(6, {Metric.TEMPERATURE: [2.0] * 12}, acquired=13)
    both = [late, early]
    assert read(both, Metric.TEMPERATURE, cutoff=12) == [(hour, 1.0) for hour in range(12)]
    # Each hour uses the last run that was issued before it, so the first hours stay as they were.
    assert read(both, Metric.TEMPERATURE, cutoff=13) == [
        (hour, 1.0 if hour < 6 else 2.0) for hour in range(18)
    ]
    assert read(both, Metric.TEMPERATURE, cutoff=6) == []


def test_products_stay_separate_and_a_gap_stays_a_gap() -> None:
    forecast = batch(0, {Metric.TEMPERATURE: [1.0] * 24, Metric.WIND_GUST: [9.0] * 24})
    history = batch(0, {Metric.TEMPERATURE: [3.0, None, 5.0]}, issued=False)
    stay = Stay(Subject(site_id="one"), window(0, 24))
    listed, cutoff = [forecast, history], START + DAY
    found = weather_facts(listed, stay, Product.REANALYSIS, cutoff)
    assert [(item.metric, item.value, item.sample_count, item.basis) for item in found] == [
        (Metric.TEMPERATURE, 4.0, 2, "reanalysis"),
        (Metric.TEMPERATURE_LOW, 3.0, 2, "reanalysis"),
    ]
    assert {item.basis for item in weather_facts(listed, stay, Product.FORECAST, cutoff)} == {
        "forecast"
    }
    assert [item.window for item in found] == [window(0, 3)] * 2
    assert "2 of these 3 hours are known" in found[0].derivation
    [points] = weather_series(
        listed, stay, Product.REANALYSIS, Metric.TEMPERATURE, stay.window, cutoff
    )
    assert [point.value for point in points.points][:4] == [3.0, None, 5.0, None]
    # The temperature of the reanalysis covers only a part of the day.
    partial = Limitation.WEATHER_PARTIAL
    assert missing_weather(listed, stay, cutoff) == (partial, Limitation.REANALYSIS_LATER)
    assert missing_weather([history], stay, cutoff) == (
        Limitation.WEATHER_MISSING,
        partial,
        Limitation.REANALYSIS_LATER,
    )


def test_history_arrives_later_only_for_recent_days() -> None:
    stay = Stay(Subject(site_id="one"), window(0, 24))
    forecast = [batch(0, {Metric.TEMPERATURE: [1.0] * 24})]
    later, never = (Limitation.REANALYSIS_LATER,), (Limitation.REANALYSIS_MISSING,)
    assert missing_weather(forecast, stay, START + 3 * DAY) == later
    assert missing_weather(forecast, stay, START + 6 * DAY - HOUR) == later
    # BunnyUI asks for this day from now on, so it is missing and no longer late.
    now = START + 6 * DAY
    assert {fetch.product: fetch.until for fetch in due([], [], now)}[Product.REANALYSIS] == (
        stay.window.until
    )
    assert missing_weather(forecast, stay, now) == never
    assert missing_weather(forecast, stay, START + 120 * DAY) == never


def test_an_incomplete_amount_names_the_hours_that_it_covers() -> None:
    # The amount of the last hour stands at midnight of the next day, which is not known.
    values: dict[Metric, list[float | None]] = {
        Metric.TEMPERATURE: [5.0] * 24,
        Metric.PRECIPITATION: [None, *([0.5] * 23)],
    }
    listed = [batch(0, values, issued=False)]
    stay, cutoff = Stay(Subject(site_id="one"), window(0, 24)), START + 30 * DAY
    facts = {item.metric: item for item in weather_facts(listed, stay, Product.REANALYSIS, cutoff)}
    assert (facts[Metric.TEMPERATURE].window, facts[Metric.TEMPERATURE].sample_count) == (
        window(0, 24),
        24,
    )
    amount = facts[Metric.PRECIPITATION]
    assert (amount.value, amount.window, amount.sample_count) == (11.5, window(0, 23), 23)
    assert missing_weather(listed, stay, cutoff) == (Limitation.WEATHER_PARTIAL,)
    complete = [*listed, batch(24, {Metric.PRECIPITATION: [0.5]}, issued=False)]
    assert missing_weather(complete, stay, cutoff) == ()
    # A window without a full hour has no value, and it says so.
    short = replace(stay, window=window(1.25, 1.75))
    assert weather_facts(listed, short, Product.REANALYSIS, cutoff) == ()
    assert missing_weather(listed, short, cutoff) == (Limitation.WEATHER_MISSING,)


def test_values_of_two_grid_cells_stay_apart() -> None:
    first = batch(0, {Metric.TEMPERATURE: [1.0] * 12})
    other = batch(6, {Metric.TEMPERATURE: [3.0] * 12}, cell="-48.00, -123.25")
    stay = Stay(Subject(site_id="one"), window(0, 18))
    found = [
        item
        for item in weather_facts([first, other], stay, Product.FORECAST, START + DAY)
        if item.metric is Metric.TEMPERATURE
    ]
    assert [
        (item.value, item.window, item.weather.cell, item.weather.issued_at)
        for item in found
        if item.weather is not None
    ] == [
        (1.0, window(0, 6), first.cell, START),
        (3.0, window(6, 18), other.cell, START + 6 * HOUR),
    ]
    listed = weather_series(
        [first, other], stay, Product.FORECAST, Metric.TEMPERATURE, stay.window, START + DAY
    )
    assert [item.weather.cell for item in listed if item.weather] == [first.cell, other.cell]


def test_an_amount_keeps_its_hour_in_an_unaligned_window() -> None:
    found = batch(10, {Metric.PRECIPITATION: [None, 9.0, 2.5, None]})
    shown = window(10.5, 13.5)
    [amounts] = weather_series(
        [found],
        Stay(Subject(site_id="one"), shown),
        Product.FORECAST,
        Metric.PRECIPITATION,
        shown,
        START + DAY,
    )
    # The first amount began before the window, so it is left out.
    assert [((item.since - START) / HOUR, item.value) for item in amounts.points] == [
        (10, None),
        (11, 2.5),
        (12, None),
        (13, None),
    ]


def test_a_part_of_an_amount_is_no_value_of_its_period() -> None:
    values: dict[Metric, list[float | None]] = {
        Metric.PRECIPITATION: [0.5] * 80,
        Metric.TEMPERATURE: [5.0] * 80,
    }
    shown = window(1, 73)

    def points(metric: Metric, since: float, until: float) -> list[tuple[float | None, int]]:
        stay = Stay(Subject(site_id="one"), window(since, until))
        found = weather_series(
            [batch(0, values)], stay, Product.FORECAST, metric, shown, START + 4 * DAY
        )
        return [(point.value, point.sample_count) for item in found for point in item.points][:4]

    # The node left this site during the ninth hour. The first period begins with the window.
    assert points(Metric.PRECIPITATION, 1, 8.5) == [(2.5, 5), (None, 2), (None, 0), (None, 0)]
    assert points(Metric.PRECIPITATION, 8.5, 73) == [(None, 0), (None, 3), (3.0, 6), (3.0, 6)]
    assert points(Metric.TEMPERATURE, 1, 8.5)[1] == (5.0, 2)
    # A series without any value is no series.
    assert points(Metric.PRECIPITATION, 7, 9) == []


def test_a_summary_names_every_issue_time_and_keeps_amounts_apart_from_rates() -> None:
    values: dict[Metric, list[float | None]] = {
        Metric.PRECIPITATION: [None, *([0.5] * 12)],
        Metric.WIND_GUST: [None, *map(float, range(12))],
        Metric.SOLAR_RADIATION: [None, *([100.0, 200.0] * 6)],
    }
    listed = [batch(0, values, acquired=7), batch(6, values, acquired=13)]
    stay = Stay(Subject(site_id="one"), window(0, 12))
    facts = {
        item.metric: item
        for item in weather_facts(listed, stay, Product.FORECAST, START + 24 * HOUR)
    }
    amount = facts[Metric.PRECIPITATION]
    assert (amount.value, amount.unit.value, amount.sample_count) == (6.0, "mm", 12)
    assert "Sum" in amount.derivation
    assert facts[Metric.WIND_GUST].value == 5.0
    assert facts[Metric.SOLAR_RADIATION].value == 150.0
    assert amount.weather is not None
    assert (amount.weather.issued_at, amount.weather.last_issued_at) == (START, START + 6 * HOUR)
    assert amount.weather.acquired_at == START + 13 * HOUR


# Places


def test_a_site_keeps_only_a_rounded_place() -> None:
    assert Place(45.123456, -0.04) == Place(45.1, 0.0)
    assert str(Place(45.123456, -0.04).longitude) == "0.0"
    for latitude, longitude in ((90.1, 0), (0, -180.1), (float("nan"), 0)):
        with pytest.raises(AnalysisError):
            Place(latitude, longitude)
    assert MAX_SITES == 20


def test_a_moving_node_uses_the_place_that_it_had_at_the_time() -> None:
    west, east = site("west", Place(-47.9, -123.1)), site("east", Place(-47.9, -121.1))
    here, between, there = Spot(-47.9, -123.0), Spot(-47.9, -122.1), Spot(-47.9, -121.1)

    def follow(*places: tuple[float, Spot | None]):
        listed = [Whereabouts(START + hour * HOUR, spot) for hour, spot in places]
        found, limits = stays("node", spells(listed, window(0, 24)), [west, east])
        return [(stay.subject.site_id, stay.window) for stay in found], limits

    assert follow((-9, here), (6, between), (12, there), (18, None)) == (
        [("west", window(0, 6)), ("east", window(12, 18))],
        (Limitation.WEATHER_SITE_FAR, Limitation.POSITION_UNKNOWN),
    )
    # The hour from 02:00 belongs to neither place, so it has no weather.
    assert follow((0, here), (2.25, there)) == (
        [("west", window(0, 2.25)), ("east", window(2.25, 24))],
        (Limitation.WEATHER_MISSING,),
    )
    # A move that keeps the site changes nothing.
    assert follow((0, here), (2.25, Spot(-47.92, -123.05))) == ([("west", window(0, 24))], ())
    assert nearest(between, [west, east]) is None
