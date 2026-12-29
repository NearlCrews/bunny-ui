"""The lookup of a town: one request with only the typed words, and checked answers.

No test reaches a real host. The answer for Berlin has the form of the real one of
December 27, 2026.
"""

import json
import logging
from collections.abc import Callable, Iterator
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from typing import Any, cast
from urllib.parse import parse_qs, urlsplit

import pytest
from bunnyui.api import weather as weather_api
from bunnyui.api.context import Context
from bunnyui.api.errors import DETAILS, install_handlers
from bunnyui.api.middleware import RequestBoundary
from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.auth import Principal
from bunnyui.domain.weather import RATE_LIMITED, Place, WeatherError, WeatherSettings, WeatherState
from bunnyui.domain.weather_towns import MAX_TOWN_WORDS, MAX_TOWNS, Town
from bunnyui.ports.weather import TownFinder, WeatherRepository
from bunnyui.runtime import open_meteo
from bunnyui.runtime.open_meteo import OpenMeteoTowns
from bunnyui.runtime.outbound_http import HttpAnswer
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.services.weather import LOOKUP_LIMITS, WeatherService
from bunnyui_fixture.weather import AuthoredTowns
from fastapi import FastAPI
from fastapi.testclient import TestClient

NOW = datetime(2026, 12, 27, 12, tzinfo=UTC)
ORIGIN = "https://bunny.invalid"
WORDS = "Fictional Secret Village"
BERLIN: dict[str, Any] = {
    "id": 2950159,
    "name": "Berlin",
    "latitude": 52.52437,
    "longitude": 13.41053,
    "elevation": 74.0,
    "feature_code": "PPLC",
    "country_code": "DE",
    "timezone": "Europe/Berlin",
    "population": 3426354,
    "postcodes": ["10967", "13347"],
    "country": "Germany",
    "admin1": "State of Berlin",
}
FOUND = Town("Berlin", "State of Berlin", "Germany", Place(52.5, 13.4))


def principal(*permissions: str) -> Principal:
    return Principal("one", "session", "owner", frozenset(permissions))


ADMIN = principal("admin")


def finder(value: object, status: int = 200, retry_after: str | None = None) -> OpenMeteoTowns:
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return OpenMeteoTowns(lambda _url: HttpAnswer(status, raw, retry_after), lambda: NOW)


def refusal(value: object, status: int = 200) -> str:
    with pytest.raises(WeatherError) as error:
        finder(value, status).find("Berlin")
    return error.value.code


def service(
    towns: TownFinder | None, clock: Callable[[], datetime] = lambda: NOW
) -> WeatherService:
    # A lookup never touches the storage.
    return WeatherService(cast(WeatherRepository, None), towns, clock)


# The request and its answer


def test_a_request_contains_the_typed_words_and_nothing_else() -> None:
    seen: list[str] = []

    def get(url: str) -> HttpAnswer:
        seen.append(url)
        return HttpAnswer(200, json.dumps({"results": [BERLIN]}).encode())

    assert OpenMeteoTowns(get).find("São Paulo & Co, Brazil") == (FOUND,)
    (url,) = seen
    parts = urlsplit(url)
    assert f"{parts.scheme}://{parts.netloc}{parts.path}" == (
        "https://geocoding-api.open-meteo.com/v1/search"
    )
    assert parse_qs(parts.query) == {
        "name": ["São Paulo & Co, Brazil"],
        "count": [str(MAX_TOWNS)],
        "language": ["en"],
        "format": ["json"],
    }


def test_an_answer_without_a_result_is_empty_and_not_a_failure() -> None:
    assert finder({"generationtime_ms": 0.15}).find("Berlin, Japan") == ()
    assert finder({"results": []}).find("Berlin, Japan") == ()


def test_missing_areas_stay_unknown_and_equal_towns_appear_once() -> None:
    bare = {"name": "Berlin", "latitude": 52.5, "longitude": 13.4}
    near = {**BERLIN, "latitude": 52.51}
    assert finder({"results": [BERLIN, near, {**bare, "admin1": ""}]}).find("Berlin") == (
        FOUND,
        Town("Berlin", None, None, Place(52.5, 13.4)),
    )


@pytest.mark.parametrize(
    "change",
    [
        {"name": None},
        {"name": "   "},
        {"name": 5},
        {"name": "x" * 101},
        {"name": "Ber\u202elin"},
        {"name": "Ber\nlin"},
        {"admin1": ["State"]},
        {"country": "Ger\u200bmany"},
        {"latitude": "52.5"},
        {"latitude": True},
        {"latitude": 91},
        {"latitude": None},
        {"longitude": -181},
        {"longitude": 10**400},
        {"longitude": float("nan")},
        {"longitude": float("inf")},
    ],
)
def test_an_unusable_town_is_left_out(change: dict[str, Any]) -> None:
    hostile = {**BERLIN, **change}
    assert finder({"results": [hostile, BERLIN]}).find("Berlin") == (FOUND,)
    assert refusal({"results": [hostile]}) == "weather_answer_invalid"


@pytest.mark.parametrize(
    "value",
    [
        b"",
        b"<html>",
        b"[" * 100_000,
        [BERLIN],
        {"results": {"0": BERLIN}},
        {"results": None},
        {"results": ["Berlin", None]},
        {"error": True, "reason": "Fictional"},
    ],
)
def test_an_answer_of_another_form_is_refused(value: object) -> None:
    assert refusal(value) == "weather_answer_invalid"


def test_more_towns_than_wanted_are_not_read() -> None:
    many = [{**BERLIN, "name": f"Berlin {index}"} for index in range(50)]
    assert len(finder({"results": many}).find("Berlin")) == MAX_TOWNS


@pytest.mark.parametrize(
    ("status", "code"),
    [(400, "weather_request_refused"), (429, RATE_LIMITED), (500, "weather_unavailable")],
)
def test_a_refusal_has_a_stable_code(status: int, code: str) -> None:
    assert refusal({"error": True, "reason": WORDS}, status) == code


# The connection


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    reply: dict[str, Any] = {"status": 200, "body": b"", "wait": 0.0, "seen": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            reply["seen"].append(self.path)
            sleep(reply["wait"])
            self.send_response(reply["status"])
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            # The client can be gone after its time.
            with suppress(OSError):
                self.wfile.write(reply["body"])

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(open_meteo, "TOWN_URL", f"http://127.0.0.1:{server.server_port}/v1")
    try:
        yield reply
    finally:
        server.shutdown()
        server.server_close()


def test_the_connection_is_bounded_and_follows_no_redirect(
    host: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    towns = OpenMeteoTowns()

    def refused() -> str:
        with pytest.raises(WeatherError) as error:
            towns.find("Berlin")
        return error.value.code

    host["body"] = json.dumps({"results": [BERLIN]}).encode()
    assert towns.find("Berlin") == (FOUND,)
    host["status"] = 302
    assert refused() == "weather_unavailable"
    assert len(host["seen"]) == 2 and not any("elsewhere" in path for path in host["seen"])
    host.update(status=200, body=b" " * (open_meteo.MAX_TOWN_ANSWER + 1))
    assert refused() == "weather_unreachable"
    monkeypatch.setattr(open_meteo, "TOWN_SECONDS", 0.2)
    host.update(body=b"{}", wait=2.0)
    started = monotonic()
    assert refused() == "weather_unreachable"
    assert monotonic() - started < 1.5
    monkeypatch.setattr(open_meteo, "TOWN_URL", "http://127.0.0.1:9/v1")
    assert refused() == "weather_unreachable"


# Permission, budget, and words


class Recorder:
    def __init__(self, error: WeatherError | None = None) -> None:
        self.error, self.words = error, list[str]()

    def find(self, words: str) -> tuple[Town, ...]:
        self.words.append(words)
        if self.error is not None:
            raise self.error
        return (FOUND,)


def failure(target: WeatherService, words: str = "Berlin", who: Principal = ADMIN) -> str:
    with pytest.raises(AnalysisError) as error:
        target.find_towns(who, words)
    assert error.value.code in DETAILS
    return error.value.code


@pytest.mark.parametrize("words", ["", " ", "B", "  B  ", "x" * (MAX_TOWN_WORDS + 1), "Ber\x00lin"])
def test_words_that_cannot_name_a_town_do_not_leave(words: str) -> None:
    towns = Recorder()
    assert failure(service(towns), words) == "invalid_town"
    assert towns.words == []


def test_spaces_do_not_matter() -> None:
    towns = Recorder()
    service(towns).find_towns(ADMIN, "  New \t York ")
    assert towns.words == ["New York"]


def test_the_budget_stops_requests_before_they_leave() -> None:
    now = NOW
    towns = Recorder()
    target = service(towns, lambda: now)
    (minute, few), (day, many) = LOOKUP_LIMITS
    for _ in range(few):
        target.find_towns(ADMIN, "Berlin")
    assert failure(target) == "town_lookup_limit"
    assert len(towns.words) == few
    while len(towns.words) < many:
        now += minute
        for _ in range(few):
            target.find_towns(ADMIN, "Berlin")
    now += minute
    assert failure(target) == "town_lookup_limit"
    now = NOW + day
    target.find_towns(ADMIN, "Berlin")
    assert len(towns.words) == many + 1


@pytest.mark.parametrize(
    ("wait", "seconds"),
    [(None, 60), (timedelta(seconds=1), 60), (timedelta(minutes=5), 300)],
)
def test_a_limit_of_the_provider_is_followed(wait: timedelta | None, seconds: int) -> None:
    now = NOW
    towns = Recorder(WeatherError(RATE_LIMITED, wait))
    target = service(towns, lambda: now)
    assert failure(target) == "town_lookup_rate_limited"
    towns.error = None
    now += timedelta(seconds=seconds - 1)
    assert failure(target) == "town_lookup_rate_limited"
    assert len(towns.words) == 1
    now += timedelta(seconds=1)
    assert target.find_towns(ADMIN, "Berlin").towns == (FOUND,)


def test_the_provider_can_name_its_wait_as_a_date() -> None:
    later = format_datetime(NOW + timedelta(minutes=3), usegmt=True)
    with pytest.raises(WeatherError) as error:
        finder({}, 429, later).find("Berlin")
    assert error.value.retry_after == timedelta(minutes=3)


@pytest.mark.parametrize(
    ("code", "shown"),
    [
        ("weather_unreachable", "town_lookup_unreachable"),
        ("weather_unavailable", "town_lookup_failed"),
        ("weather_request_refused", "town_lookup_failed"),
        ("weather_answer_invalid", "town_lookup_failed"),
    ],
)
def test_a_failure_says_what_to_do(code: str, shown: str) -> None:
    assert failure(service(Recorder(WeatherError(code)))) == shown
    assert "coordinates" in DETAILS[shown]


def test_the_replay_finds_its_own_towns() -> None:
    target = service(AuthoredTowns())
    assert len(target.find_towns(ADMIN, "Berlin").towns) == 3
    assert target.find_towns(ADMIN, "Nowhere").towns == ()


# The route


class Access:
    """An access service that knows one caller."""

    caller = ADMIN

    def authenticate(self, _bearer: str | None, _cookie: str | None) -> Principal:
        return self.caller


@pytest.fixture
def access() -> Access:
    return Access()


def client(
    access: Access, towns: TownFinder, repository: WeatherRepository | None = None
) -> TestClient:
    context = Context(
        cast(AuthService, access),
        cast(ObservationService, None),
        PluginLoader({}),
        ORIGIN,
        lambda: True,
        True,
        weather=WeatherService(repository, towns) if repository is not None else service(towns),
    )
    app = FastAPI()
    app.add_middleware(RequestBoundary, origin=ORIGIN)
    install_handlers(app)
    app.include_router(weather_api.router(context))
    return TestClient(app, base_url=ORIGIN, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("permissions", "expected"),
    [
        (("admin",), 200),
        (("analysis:use", "observe:read"), 200),
        (("analysis:use",), 403),
        (("observe:read",), 403),
        ((), 403),
    ],
)
def test_who_can_read_weather_settings(
    access: Access, permissions: tuple[str, ...], expected: int
) -> None:
    class Repository:
        def state(self) -> WeatherState:
            return WeatherState(WeatherSettings(7, True), (), True)

    access.caller = principal(*permissions)
    answer = client(access, Recorder(), cast(WeatherRepository, Repository())).get(
        "/api/v1/weather"
    )
    assert answer.status_code == expected
    if expected == 200:
        assert answer.json()["settings"] == {"revision": 7, "enabled": True}
    else:
        assert answer.json()["code"] == "permission_denied"


def look_up(web: TestClient, words: object = WORDS, origin: str = ORIGIN) -> Any:
    return web.post(
        "/api/v1/weather/town-searches", json={"words": words}, headers={"Origin": origin}
    )


def test_the_route_returns_only_the_rounded_place(access: Access) -> None:
    answer = look_up(client(access, finder({"results": [BERLIN]})))
    assert answer.status_code == 200
    assert answer.json() == {
        "towns": [
            {
                "name": "Berlin",
                "region": "State of Berlin",
                "country": "Germany",
                "place": {"latitude": 52.5, "longitude": 13.4},
            }
        ]
    }


def test_only_an_administrator_of_this_origin_can_look_up_a_town(access: Access) -> None:
    towns = Recorder()
    web = client(access, towns)
    assert look_up(web, origin="https://other.invalid").status_code == 403
    access.caller = principal("observe:read", "analysis:use")
    assert look_up(web).json()["code"] == "permission_denied"
    with pytest.raises(Exception, match="permission_denied"):
        service(towns).find_towns(access.caller, WORDS)
    assert towns.words == []


def test_no_log_line_and_no_problem_repeats_the_words(
    access: Access, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    caplog.set_level(logging.DEBUG)

    class Broken:
        def find(self, words: str) -> tuple[Town, ...]:
            raise RuntimeError(words)

    seen: list[int] = []
    for towns, words in (
        (finder({"results": [BERLIN]}), WORDS),
        (finder({}), WORDS),
        (finder({"error": True, "reason": WORDS}, 400), WORDS),
        (Recorder(WeatherError("weather_unreachable")), WORDS),
        (Recorder(), WORDS + "\x00"),
        (Recorder(), WORDS * 10),
        (Recorder(), [WORDS]),
        (Broken(), WORDS),
    ):
        answer = look_up(client(access, towns), words)
        seen.append(answer.status_code)
        assert WORDS not in answer.text
    assert seen == [200, 503, 503, 503, 422, 422, 422, 503]
    # The client of the test names its own requests, but the words are in the body.
    assert WORDS not in caplog.text
    assert not any(WORDS in repr(vars(record)) for record in caplog.records)
    out, err = capfd.readouterr()
    assert WORDS not in out + err
