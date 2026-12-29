"""Stored weather beside the mesh: its sites, its requests, its limits, and its use."""

import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.analysis import AnalysisScope, Limitation, Metric
from bunnyui.domain.analysis_runs import RunState
from bunnyui.domain.auth import Permission, Principal
from bunnyui.domain.observations import utc_now
from bunnyui.domain.weather import (
    DAY as ONE_DAY,
)
from bunnyui.domain.weather import (
    HOUR,
    Batch,
    Claim,
    Fetch,
    Place,
    Product,
    WeatherError,
    WeatherRequest,
)
from bunnyui.domain.workspace import (
    REFERENCE_TIME,
    PositionRecord,
    ReplayBatch,
    TimeRange,
    WorkspaceFilters,
)
from bunnyui.runtime.weather_keeper import WeatherKeeper
from bunnyui.services.analytics import AnalyticsService
from bunnyui.services.weather import WeatherService
from bunnyui.storage.analysis_maintenance import sweep_analysis
from bunnyui.storage.analytics import PostgresAnalyticsRepository
from bunnyui.storage.database import Database
from bunnyui.storage.replay import ReplayPosition, encode_replay
from bunnyui.storage.retention_tables import StoragePolicyRow, StoragePressureRow
from bunnyui.storage.source_tables import PositionRemovalRow
from bunnyui.storage.weather import PostgresWeatherFeed, PostgresWeatherRepository
from bunnyui.storage.weather_tables import WeatherBatchRow, WeatherSiteRow
from bunnyui_fixture.weather import AuthoredWeather
from sqlalchemy import func, select, text, update
from sqlalchemy.exc import SQLAlchemyError

from backend.tests.analysis.desk import Desk, answered, called
from backend.tests.analysis.test_mesh_facts import at, collected, install, links, period
from backend.tests.analysis.test_outbound_payloads import candidate
from backend.tests.history_api.support import (
    ORIGIN,
    Harness,
    audits,
    expect_problem,
    install_fixture,
    open_harness,
)
from backend.tests.retention.support import (
    NODE,
    OTHER_SOURCE,
    RECEIVER,
    SOURCE,
    packet,
    reception,
    telemetry,
)

pytestmark = pytest.mark.integration
# Fictional places in the open ocean. The exact coordinates of the first one must never appear.
EXACT = {"latitude": -47.9412345, "longitude": -123.0612345}
ANALYST = Principal(
    "fictional", "session", "fictional", frozenset({Permission.ANALYSIS, Permission.OBSERVE})
)
WEST = Place(-47.9, -123.1)


class Provider:
    """A weather host that records what it receives, and answers with authored weather."""

    def __init__(self) -> None:
        self.seen: list[tuple[Place, Fetch]] = []
        self.fail: str | None = None
        self.failing = set(Product)
        self.wait: timedelta | None = None
        # Called while a request is on its way.
        self.during: Callable[[], None] = lambda: None
        self.now = utc_now()

    def fetch(self, place: Place, wanted: Fetch) -> Batch:
        self.seen.append((place, wanted))
        self.during()
        if self.fail is not None and wanted.product in self.failing:
            raise WeatherError(self.fail, self.wait)
        return AuthoredWeather(lambda: self.now).fetch(place, wanted)


class Weather:
    def __init__(self, harness: Harness, database: Database) -> None:
        self.harness, self.database = harness, database
        self.provider = Provider()

    def clock(self) -> datetime:
        return self.provider.now

    @property
    def feed(self) -> PostgresWeatherFeed:
        return PostgresWeatherFeed(self.database, self.clock)

    def call(self, method: str, path: str, body: object = None, **headers: str) -> Any:
        return self.harness.client.request(
            method,
            "/api/v1/weather" + path,
            json=body,
            headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4()), **headers},
        )

    def turn(self, on: bool) -> None:
        revision = self.harness.read("/weather")["settings"]["revision"]
        response = self.call("PUT", "/settings", {"revision": revision, "enabled": on})
        assert response.status_code == 200, response.text

    def add(self, name: str = "Hill cabin", **place: float) -> str:
        response = self.call("POST", "/sites", {"name": name, **(place or EXACT)})
        assert response.status_code == 201, response.text
        return next(
            item["site"]["id"] for item in response.json()["sites"] if item["site"]["name"] == name
        )

    def keep(self) -> int:
        """Let the keeper work until nothing is missing, and count its rounds."""
        keeper, rounds = WeatherKeeper(self.feed, self.provider), 0
        while keeper.fetch_once(Event()):
            rounds += 1
            assert rounds < 50
        return rounds

    def store(self, site: str, product: Product, hour: float, hours: int, acquired: float) -> None:
        since = at(hour)
        wanted = Fetch(product, since, since + hours * HOUR)
        batch = AuthoredWeather(lambda: at(acquired)).fetch(WEST, wanted)
        self.feed.record(site, [batch])


@pytest.fixture
def weather(database: Database) -> Iterator[Weather]:
    service = WeatherService(PostgresWeatherRepository(database))
    with open_harness(database, weather_service=service) as harness:
        yield Weather(harness, database)


def test_an_administrator_chooses_sites_and_only_a_rounded_place_is_kept(weather: Weather) -> None:
    site = weather.add()
    state = weather.harness.read("/weather")
    assert state["settings"] == {"revision": 0, "enabled": False}
    [found] = state["sites"]
    assert found["site"]["place"] == {"latitude": -47.9, "longitude": -123.1}
    with weather.database.session() as session:
        rows = session.execute(text("SELECT to_jsonb(weather_site)::text FROM weather_site"))
        logged = session.execute(text("SELECT to_jsonb(r)::text FROM cached_receipt r")).all()
        assert "12345" not in str([*rows, *logged])
    # The database refuses an exact place, whatever a later caller does.
    with pytest.raises(SQLAlchemyError, match="rounded"), weather.database.session() as session:
        session.execute(text("UPDATE weather_site SET latitude = 47.94123"))

    expect_problem(
        weather.call("POST", "/sites", {"name": "Hill cabin", **EXACT}), 409, "weather_site_exists"
    )
    expect_problem(weather.call("POST", "/sites", {"name": " ", **EXACT}), 422, "invalid_site_name")
    renamed = {"name": "Harbor", "revision": 1}
    assert weather.call("PUT", f"/sites/{site}", renamed).status_code == 200
    expect_problem(weather.call("PUT", f"/sites/{site}", renamed), 409, "revision_conflict")
    assert weather.call("DELETE", f"/sites/{site}").json()["sites"] == []
    expect_problem(weather.call("DELETE", f"/sites/{site}"), 404, "weather_site_not_found")
    assert [result for *_, result in audits(weather.database, "weather.site.add")] == ["added"]


def test_only_an_administrator_changes_weather(weather: Weather) -> None:
    reader = weather.harness.credential("observe:read", "analysis:use")
    assert weather.harness.get("/weather", reader).status_code == 200
    expect_problem(
        weather.call("PUT", "/settings", {"revision": 0, "enabled": True}, **reader),
        403,
        "permission_denied",
    )
    expect_problem(
        weather.harness.get("/weather", weather.harness.credential("observe:read")),
        403,
        "permission_denied",
    )


def test_nothing_is_requested_before_weather_is_on(weather: Weather) -> None:
    weather.add()
    assert weather.keep() == 0 and weather.provider.seen == []
    weather.turn(True)
    assert weather.keep() > 0
    assert {place for place, _ in weather.provider.seen} == {WEST}
    asked = len(weather.provider.seen)
    # Everything that exists is stored, so nothing is asked for twice.
    # Early in the day, the first run is not ready, so one forecast fewer exists.
    assert asked == len({wanted for _, wanted in weather.provider.seen}) in {9, 10}
    assert weather.keep() == 0
    weather.turn(False)
    weather.provider.now += timedelta(days=1)
    assert weather.keep() == 0 and len(weather.provider.seen) == asked
    [found] = weather.harness.read("/weather")["sites"]
    assert found["forecast_issued_at"] is not None and found["reanalysis_until"] is not None


def test_a_failure_is_shown_and_tried_again_after_an_hour(weather: Weather) -> None:
    weather.add()
    weather.turn(True)
    weather.provider.fail = "weather_unreachable"
    assert weather.keep() == 2 and len(weather.provider.seen) == 2
    [found] = weather.harness.read("/weather")["sites"]
    assert found["site"]["code"] == "weather_unreachable"
    weather.provider.fail = None
    weather.provider.now += timedelta(minutes=59)
    assert weather.keep() == 0
    weather.provider.now += timedelta(hours=1)
    assert weather.keep() > 1
    [found] = weather.harness.read("/weather")["sites"]
    assert found["site"]["code"] is None


def products(weather: Weather) -> list[str]:
    return [wanted.product.value for _, wanted in weather.provider.seen]


@pytest.mark.parametrize("failing", Product)
def test_one_failing_product_does_not_stop_the_other(weather: Weather, failing: Product) -> None:
    weather.add()
    weather.turn(True)
    weather.provider.fail, weather.provider.failing = "weather_unavailable", {failing}
    weather.keep()
    [other] = set(Product) - {failing}
    assert products(weather).count(failing) == 1
    assert products(weather).count(other) >= 3
    [found] = weather.harness.read("/weather")["sites"]
    # The other product is stored, and the site still shows the problem.
    assert found[f"{other}_until"] is not None and found[f"{failing}_until"] is None
    assert found["site"]["code"] == "weather_unavailable"


def test_a_rate_limit_stops_every_request_for_the_time_that_it_names(weather: Weather) -> None:
    weather.add()
    weather.add("Harbor", latitude=-47.9, longitude=-121.1)
    weather.turn(True)
    weather.provider.fail, weather.provider.wait = "weather_rate_limited", 3 * HOUR
    assert weather.keep() == 1 and len(weather.provider.seen) == 1
    weather.provider.now += timedelta(hours=2, minutes=59)
    assert weather.keep() == 0
    weather.provider.fail = None
    weather.provider.now += timedelta(minutes=1)
    assert weather.keep() > 2
    assert len({place for place, _ in weather.provider.seen}) == 2


@pytest.mark.parametrize("change", ["off", "deleted"])
def test_no_request_follows_the_end_of_weather(weather: Weather, change: str) -> None:
    site = weather.add()
    weather.turn(True)

    def end() -> None:
        weather.provider.during = lambda: None
        if change == "off":
            weather.turn(False)
        else:
            assert weather.call("DELETE", f"/sites/{site}").status_code == 200

    # The change happens while the first product is on its way. The second one is due as well.
    weather.provider.during = end
    assert weather.keep() == 1
    assert len(weather.provider.seen) == 1


@pytest.mark.parametrize("change", ["off", "deleted", "refused"])
def test_a_place_does_not_leave_when_weather_ends_before_its_request(
    weather: Weather, change: str
) -> None:
    site = weather.add()
    weather.turn(True)

    class Slow(PostgresWeatherFeed):
        """Another change is committed after the claim, and before the request."""

        def claim(self) -> Claim | None:
            claim = super().claim()
            assert claim is not None
            if change == "off":
                weather.turn(False)
            elif change == "deleted":
                assert weather.call("DELETE", f"/sites/{site}").status_code == 200
            else:
                weather.feed.fail(claim, WeatherError("weather_rate_limited", HOUR))
            return claim

    keeper = WeatherKeeper(Slow(weather.database, weather.clock), weather.provider)
    assert not keeper.fetch_once(Event())
    assert weather.provider.seen == []


@pytest.mark.parametrize("waits", [(180, 1), (1, 180)])
def test_the_longest_wait_of_two_refusals_counts(weather: Weather, waits: tuple[int, int]) -> None:
    weather.add()
    weather.add("Harbor", latitude=-47.9, longitude=-121.1)
    weather.turn(True)
    claims = [weather.feed.claim() for _ in waits]
    for claim, minutes in zip(claims, waits, strict=True):
        assert claim is not None
        weather.feed.fail(claim, WeatherError("weather_rate_limited", timedelta(minutes=minutes)))
    weather.provider.now += timedelta(minutes=179)
    assert weather.feed.claim() is None
    weather.provider.now += timedelta(minutes=1)
    assert weather.feed.claim() is not None


def test_the_waits_of_the_authored_replay_end(weather: Weather) -> None:
    """The time of its weather stands still, also after a restart."""

    def feed() -> PostgresWeatherFeed:
        return PostgresWeatherFeed(weather.database, lambda: REFERENCE_TIME, weather.clock)

    weather.add()
    weather.turn(True)
    lost, failed = feed().claim(), feed().claim()
    assert lost is not None and failed is not None
    feed().fail(failed, WeatherError("weather_unavailable"))
    assert feed().claim() is None
    weather.provider.now += timedelta(minutes=2)
    assert feed().claim() == lost
    weather.provider.now += timedelta(hours=1)
    assert {feed().claim(), feed().claim()} == {lost, failed}
    assert lost.fetch.until <= REFERENCE_TIME + timedelta(days=30)


def test_two_processes_never_ask_for_the_same_answer(weather: Weather) -> None:
    weather.add()
    weather.turn(True)
    other, rounds = Provider(), 0
    second = WeatherKeeper(weather.feed, other)

    def overlap() -> None:
        nonlocal rounds
        rounds += second.fetch_once(Event())

    weather.provider.during = overlap
    weather.keep()
    asked = [wanted for _, wanted in (*weather.provider.seen, *other.seen)]
    assert rounds > 0 and len(asked) == len(set(asked)) >= 9


def test_a_request_without_a_result_is_made_again(weather: Weather) -> None:
    # Let the lease expire within the same forecast hour.
    hour = weather.provider.now.replace(minute=0, second=0, microsecond=0)
    weather.provider.now = hour + timedelta(hours=1, minutes=5)
    weather.add()
    weather.turn(True)
    lost = weather.feed.claim()
    assert lost is not None
    following = weather.feed.claim()
    assert following is not None and following.fetch.product is not lost.fetch.product
    assert weather.feed.claim() is None
    weather.provider.now += timedelta(minutes=2)
    assert weather.feed.claim() == lost


def press(database: Database, stage: str, limit: int = 20 * 1024**3) -> None:
    now = utc_now()
    with database.session() as session:
        session.merge(StoragePolicyRow(id=1, revision=1, limit_bytes=limit, minimum_free_bytes=0))
        session.merge(
            StoragePressureRow(
                id=1,
                stage=stage,
                policy_revision=1,
                checked_at=now,
                changed_at=now,
                unknown_probes=[],
            )
        )


@pytest.mark.parametrize(
    ("stage", "limit", "paused"),
    [
        ("raw_limited", 20 * 1024**3, None),
        ("detail_limited", 20 * 1024**3, "weather_storage_limited"),
        ("stopped", 20 * 1024**3, "weather_storage_limited"),
        # The first answer already takes more than two percent of this limit.
        ("normal", 10_000, "weather_storage_full"),
    ],
)
def test_weather_stops_growing_when_storage_is_short(
    weather: Weather, stage: str, limit: int, paused: str | None
) -> None:
    weather.store(weather.add(), Product.FORECAST, 0, 72, 7)
    weather.turn(True)
    press(weather.database, stage, limit)
    assert weather.harness.read("/weather")["paused"] == paused
    assert (weather.keep() == 0) == (paused is not None)


def test_weather_goes_on_in_the_space_that_old_answers_leave(weather: Weather) -> None:
    site = weather.add()
    for day in range(12):
        weather.store(site, Product.REANALYSIS, 24 * day, 24, 200)
    weather.turn(True)
    with weather.database.session() as session:
        size = session.scalar(text("SELECT pg_total_relation_size('weather_batch')"))
        used = session.scalar(text('SELECT sum(pg_column_size("values")) FROM weather_batch'))
    assert size is not None and used is not None and size > used
    # The rows fill their share, so nothing is added.
    press(weather.database, "normal", int(used) * 50)
    assert weather.harness.read("/weather")["paused"] == "weather_storage_full"
    with weather.database.session() as session:
        assert sweep_analysis(session, at(24 * 6 + 12) + timedelta(days=400)) == 6
    with weather.database.session() as session:
        after = session.scalar(text("SELECT pg_total_relation_size('weather_batch')"))
    assert after == size
    assert weather.harness.read("/weather")["paused"] is None
    assert weather.feed.claim() is not None


@pytest.mark.parametrize(
    ("statement", "name"),
    [
        ("UPDATE weather_site SET latitude = 90.1", "ck_weather_site_place"),
        ("UPDATE weather_site SET longitude = -180.1", "ck_weather_site_place"),
        ("UPDATE weather_batch SET product = 'radar', issued_at = NULL", "product"),
        ("UPDATE weather_batch SET until = since", "ck_weather_batch_period"),
        ("UPDATE weather_batch SET issued_at = NULL", "ck_weather_batch_issued"),
        ("UPDATE weather_attempt SET product = 'radar'", "ck_weather_attempt_product"),
    ],
)
def test_the_database_refuses_what_no_reader_understands(
    weather: Weather, statement: str, name: str
) -> None:
    site = weather.add("Pole", latitude=-90, longitude=180)
    weather.store(site, Product.FORECAST, 0, 72, 7)
    with pytest.raises(SQLAlchemyError, match=name), weather.database.session() as session:
        session.execute(text(statement))


def test_a_stored_answer_never_changes_and_leaves_with_its_site(weather: Weather) -> None:
    site = weather.add()
    weather.store(site, Product.FORECAST, 0, 72, 7)
    weather.store(site, Product.FORECAST, 0, 48, 9)
    with weather.database.session() as session:
        row = session.scalars(select(WeatherBatchRow)).one()
        assert (row.acquired_at, row.until) == (at(7), at(72))
    # The process that adds answers cannot change one.
    connectors = weather.feed._database  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(SQLAlchemyError, match="denied"), connectors.session() as session:
        session.execute(text("UPDATE weather_batch SET acquired_at = now()"))
    weather.call("DELETE", f"/sites/{site}")
    # An answer that arrives after the deletion is dropped.
    weather.store(site, Product.FORECAST, 6, 72, 13)
    with weather.database.session() as session:
        assert session.scalar(select(func.count()).select_from(WeatherBatchRow)) == 0


def test_old_weather_expires_and_the_site_stays(weather: Weather) -> None:
    site = weather.add()
    weather.store(site, Product.REANALYSIS, 0, 24, 200)
    weather.store(site, Product.REANALYSIS, 24, 24, 200)
    with weather.database.session() as session:
        assert sweep_analysis(session, at(48) + timedelta(days=399)) == 0
        assert sweep_analysis(session, at(36) + timedelta(days=400)) == 1
        assert session.scalar(select(func.count()).select_from(WeatherBatchRow)) == 1
        assert session.scalar(select(func.count()).select_from(WeatherSiteRow)) == 1


def level(id: str, hour: float, value: float, source: str = SOURCE, **changes: Any) -> list[Any]:
    """Store one packet with a battery level, and its reception by one source."""
    return [
        packet(id),
        reception(id, id, at(hour), source_id=source, **changes),
        telemetry(
            id,
            id,
            at(hour),
            value,
            metric="battery_level",
            unit="1",
            counts_as_traffic=changes.get("counts_as_traffic", True),
        ),
    ]


def test_battery_levels_follow_the_window_and_the_source(weather: Weather) -> None:
    copied = [
        reception("early-copy", "early", at(10.6), source_id=OTHER_SOURCE),
        telemetry("early-copy", "early", at(10.6), 0.5, metric="battery_level", unit="1"),
    ]
    install(
        weather.database,
        *level("before", 10.1, 0.1),
        *level("early", 10.5, 0.5),
        *copied,
        *level("late", 11.5, 0.7, OTHER_SOURCE),
        *level("old", 11.6, 0.2, ingest_class="retained", counts_as_traffic=False),
        *level("after", 11.9, 0.1),
    )

    def shown(**filters: str) -> tuple[float, int, str | None]:
        result = weather.harness.read(
            "/analysis/weather", node=NODE, **filters, **period(10.25, 11.75)
        )
        [found] = [item for item in result["facts"] if item["metric"] == "battery_level"]
        assert found["window"]["since"] == "2026-08-03T10:15:00Z"
        return found["value"], found["sample_count"], found["subject"]["source_id"]

    assert shown() == (60.0, 2, None)
    assert shown(source=SOURCE) == (50.0, 1, SOURCE)
    assert shown(source=OTHER_SOURCE) == (60.0, 2, OTHER_SOURCE)


def test_weather_changes_place_when_the_node_does(weather: Weather) -> None:
    install(
        weather.database,
        candidate(-30, -47.92, -123.05),
        candidate(2.5, -47.92, -121.12),
        candidate(9, -47.92, -123.05),
        candidate(9.5, -47.92, -123.04),
    )
    names = {
        weather.add("West", latitude=-47.9, longitude=-123.1): "West",
        weather.add("East", latitude=-47.9, longitude=-121.1): "East",
    }
    for site in names:
        weather.store(site, Product.REANALYSIS, 0, 48, 200)
    result = weather.harness.read("/analysis/weather", node=NODE, **period(0, 24))
    lowest = [item for item in result["facts"] if item["metric"] == "temperature_low"]
    assert [
        (
            names[item["subject"]["site_id"]],
            item["window"]["since"][11:16],
            item["window"]["until"][8:16],
            item["sample_count"],
        )
        for item in lowest
    ] == [
        ("West", "00:00", "03T02:00", 2),
        ("East", "03:00", "03T09:00", 6),
        ("West", "09:00", "04T00:00", 15),
    ]
    # Nobody knows which of the two places describes the hour of the first move.
    assert "weather_missing" in result["limitations"]


def test_the_next_hours_follow_the_last_place_of_a_node(weather: Weather) -> None:
    now = (utc_now() - at(0)) / HOUR
    install(
        weather.database,
        candidate(now - 30, -47.92, -123.05),
        candidate(now - 0.05, -47.92, -121.12),
    )
    west = weather.add("West", latitude=-47.9, longitude=-123.1)
    east = weather.add("East", latitude=-47.9, longitude=-121.1)
    weather.turn(True)
    weather.keep()

    def places(ends_before: float) -> tuple[set[str], set[str]]:
        result = weather.harness.read(
            "/analysis/weather", node=NODE, **period(now - 6, now - ends_before)
        )
        found: tuple[set[str], set[str]] = (set(), set())
        for item in result["facts"]:
            ahead = datetime.fromisoformat(item["window"]["since"]) >= at(now)
            if item["weather"] is not None:
                found[ahead].add(item["subject"]["site_id"])
        return found

    # The node moved after the end of the window, and before the calculation.
    assert places(0.1) == ({west}, {east})
    # A window that ended long ago has no next hours.
    assert places(2) == ({west}, set())


def test_an_operator_position_applies_from_when_it_was_set_until_it_was_removed(
    weather: Weather,
) -> None:
    set_at, removed_at = at(6), at(18)
    record = PositionRecord(
        "authored", NODE, -121.12, -47.92, None, set_at, "operator_override", received_at=set_at
    )
    install(
        weather.database,
        candidate(-3, -47.92, -123.05),
        # A report does not move a node while an operator's position covers it.
        candidate(9, -47.92, -123.04),
        ReplayPosition(
            id="authored",
            node=NODE,
            observed_at=set_at,
            payload=encode_replay(ReplayBatch(positions=(record,)))["positions"][0],
        ),
        PositionRemovalRow(id="removal", node_id=NODE, occurred_at=removed_at),
    )
    names = {
        weather.add("West", latitude=-47.9, longitude=-123.1): "West",
        weather.add("East", latitude=-47.9, longitude=-121.1): "East",
    }
    for site in names:
        weather.store(site, Product.REANALYSIS, 0, 48, 200)

    def shown(until: float) -> list[tuple[str, int]]:
        result = weather.harness.read("/analysis/weather", node=NODE, **period(0, until))
        return [
            (names[item["subject"]["site_id"]], item["sample_count"])
            for item in result["facts"]
            if item["metric"] == "temperature_low"
        ]

    # The same hours keep their place, whatever happened after the end of the window.
    assert shown(6) == [("West", 6)]
    assert shown(12) == [("West", 6), ("East", 6)]
    assert shown(24) == [("West", 6), ("East", 12), ("West", 6)]


def test_a_present_window_ends_some_seconds_before_the_calculation(weather: Weather) -> None:
    site = weather.add()
    weather.turn(True)
    weather.keep()
    now = utc_now()
    for seconds, expected in ((1, True), (3600, False)):
        until = now - timedelta(seconds=seconds)
        since = until - timedelta(hours=6)
        result = weather.harness.read(
            "/analysis/weather", site=site, since=since.isoformat(), until=until.isoformat()
        )
        ahead = [item for item in result["facts"] if item["window"]["since"] > now.isoformat()]
        assert bool(ahead) == expected


def test_weather_stands_beside_the_signal_and_the_battery_of_the_same_time(
    weather: Weather,
) -> None:
    install(
        weather.database,
        *links(6, 1, 4.0),
        candidate(-30, -47.92, -123.05),
        candidate(12, -47.92, -121.12),
        *(row for hour in (2, 2.5, 5) for row in level(f"level-{hour}", hour, 0.5 + hour / 100)),
        collected(SOURCE, 0, 24, "connected"),
    )
    west = weather.add("West", latitude=-47.9, longitude=-123.1)
    east = weather.add("East", latitude=-47.9, longitude=-121.1)
    for site in (west, east):
        weather.store(site, Product.REANALYSIS, 0, 24, 200)
        weather.store(site, Product.FORECAST, 0, 72, 7)
    result = weather.harness.read(
        "/analysis/weather", transmitter=NODE, receiver=RECEIVER, **period(0, 24)
    )
    assert result["tool"] == "get_weather_context"
    facts = result["facts"]
    amounts = [item for item in facts if item["metric"] == "precipitation"]
    assert [
        (item["subject"]["site_id"], item["basis"], item["window"]["since"], item["sample_count"])
        for item in amounts
    ] == [
        (west, "reanalysis", "2026-08-03T00:00:00Z", 12),
        (west, "forecast", "2026-08-03T00:00:00Z", 12),
        # The amount of the last hour stands in the answer for the next day.
        (east, "reanalysis", "2026-08-03T12:00:00Z", 11),
        (east, "forecast", "2026-08-03T12:00:00Z", 12),
    ]
    assert {item["subject"]["node_id"] for item in amounts} == {NODE}
    assert amounts[2]["window"]["until"] == "2026-08-03T23:00:00Z"
    assert "weather_partial" in result["limitations"]
    [battery] = [item for item in facts if item["metric"] == "battery_level"]
    assert (battery["value"], battery["sample_count"], battery["basis"]) == (53.2, 3, "observed")

    axes = {
        tuple((point["since"], point["until"]) for point in item["points"])
        for item in result["series"]
    }
    assert len(axes) == 1
    assert {"snr_median", "battery_level", "precipitation"} <= {
        item["metric"] for item in result["series"]
    }
    # The other end reports no place, so it has no weather, and the result says so.
    assert {"position_unknown", "weather_modeled", "weather_not_cause"} <= set(
        result["limitations"]
    )
    assert {(item["id"], item["name"]) for item in result["sites"]} == {
        (west, "West"),
        (east, "East"),
    }
    assert result["attributions"] == ["Fictional weather for the authored replay."]


def test_a_view_of_an_earlier_moment_stays_as_it_was(desk: Desk) -> None:
    """The cutoff of a question decides what it can see, whatever was fetched since then."""
    feed = PostgresWeatherFeed(desk.database, desk.clock)
    repository = PostgresWeatherRepository(desk.database, desk.clock)
    owner, now = desk.owner, desk.clock()
    service = WeatherService(repository)
    service.add_site(owner, "Hill cabin", **EXACT, request_key=str(uuid4()))
    service.save(owner, 0, True, str(uuid4()))
    site = repository.state().sites[0].site.id
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0) - ONE_DAY

    def store(product: Product, since: datetime, hours: int) -> None:
        wanted = Fetch(product, since, since + hours * HOUR)
        feed.record(site, [AuthoredWeather(utc_now).fetch(WEST, wanted)])

    store(Product.FORECAST, midnight, 72)
    desk.window = None
    desk.provider.replies = [
        called(("get_weather_context", {"place": None, "since": None, "until": None}))
    ]
    first = desk.finish(desk.start())
    assert first.state is RunState.COMPLETED
    store(Product.FORECAST, midnight + 6 * HOUR, 72)
    # It ends inside the last day at every time of the day, so both products are seen.
    store(Product.REANALYSIS, midnight, (now - midnight) // HOUR - 12)
    desk.provider.replies = [
        called(("get_weather_context", {"place": "Site-1", "since": None, "until": None}))
    ]
    again = desk.finish(desk.start(desk.ask(thread_id=first.thread_id, keep_scope=True)))
    assert again.state is RunState.COMPLETED

    def seen(run: Any) -> list[tuple[Metric, float, Any]]:
        return [
            (item.metric, item.value, item.weather)
            for item in run.evidence.items.values()
            if hasattr(item, "value") and item.weather is not None
        ]

    assert seen(first) and seen(again) == seen(first)
    # The later products belong only to a view that begins after them.
    desk.clock.now = utc_now()
    desk.provider.replies = [
        called(("get_weather_context", {"place": None, "since": None, "until": None}))
    ]
    fresh = desk.finish(desk.start())
    assert fresh.state is RunState.COMPLETED
    found = {(origin.product, origin.last_issued_at) for *_, origin in seen(fresh)}
    assert ("forecast", midnight + 6 * HOUR) in found
    assert "reanalysis" in {product for product, _ in found}


def test_only_what_was_stored_at_the_cutoff_belongs_to_a_view(weather: Weather) -> None:
    """A site and an answer count from the time at which this installation had them."""
    wanted = Fetch(Product.FORECAST, at(0), at(72))
    far = weather.add("Far", latitude=-47.9, longitude=-122.9)
    # The answer arrived at 07:00, and it was stored at 09:00.
    weather.provider.now = at(9)
    weather.feed.record(far, [AuthoredWeather(lambda: at(7)).fetch(WEST, wanted)])
    near = weather.add("Near", latitude=-47.9, longitude=-123.1)
    weather.feed.record(near, [AuthoredWeather(lambda: at(7)).fetch(WEST, wanted)])
    with weather.database.session() as session:
        for site, hour in ((far, -1), (near, 10)):
            session.execute(
                update(WeatherSiteRow).values(created_at=at(hour)).where(WeatherSiteRow.id == site)
            )
    install(weather.database, candidate(-30, -47.92, -123.05))
    service = AnalyticsService(PostgresAnalyticsRepository(weather.database))
    window = TimeRange(at(0), at(6))

    def sites(hour: float) -> set[str | None]:
        scope = AnalysisScope(window, WorkspaceFilters(node=NODE), at(hour))
        result = service.weather(ANALYST, WeatherRequest(scope))
        assert result.cutoff == at(hour)
        assert (Limitation.PERIOD_NOT_FINISHED in result.limitations) == (hour < 6.25)
        return {item.subject.site_id for item in result.facts}

    assert sites(8) == set()
    assert sites(9) == {far}
    assert sites(10) == {near}


def test_a_question_about_weather_sends_no_place(desk: Desk) -> None:
    service = WeatherService(PostgresWeatherRepository(desk.database, desk.clock))
    owner = desk.owner
    # Without a site, and while weather is off, the model does not hear of the tool.
    assert "get_weather_context" not in desk.preview().turns[0].payload
    state = service.add_site(owner, "Hill cabin", **EXACT, request_key=str(uuid4()))
    assert "get_weather_context" not in desk.preview().turns[0].payload
    service.save(owner, 0, True, str(uuid4()))
    site = state.sites[0].site.id
    wanted = Fetch(Product.FORECAST, at(0), at(72))
    PostgresWeatherFeed(desk.database).record(
        site, [AuthoredWeather(lambda: at(7)).fetch(WEST, wanted)]
    )
    desk.provider.replies = [
        called(("get_weather_context", {"place": "Site-1", "since": None, "until": None})),
        answered(),
    ]
    run = desk.finish(desk.start("Did rain at Hill cabin matter?"))
    assert run.state is RunState.COMPLETED, run.code
    sent = "\n".join(desk.provider.seen)
    assert "Did rain at Site-1 matter?" in sent
    results = [
        json.loads(item["content"])
        for item in json.loads(desk.provider.seen[-1])["messages"]
        if item["role"] == "tool"
    ]
    [amount] = [item for item in results[0]["facts"] if item["metric"] == "Precipitation amount"]
    assert (amount["about"], amount["kind"]) == ({"site": "Site-1"}, "forecast")
    assert amount["issued"] == "2026-08-03T00:00Z"
    for private in ("Hill cabin", "-47.9", "123.1", "47.90", site, "Authored replay"):
        assert private not in sent
    assert run.evidence.attributions == ("Fictional weather for the authored replay.",)


def test_a_full_disk_refuses_new_questions_and_keeps_old_ones(desk: Desk) -> None:
    preview = desk.preview()
    finished = desk.finish(desk.start())
    press(desk.database, "detail_limited")
    assert desk.repository.standing().blocked == "analysis_storage_limited"
    for refused in (lambda: desk.preview(), lambda: desk.questions.start(desk.owner, preview.id)):
        with pytest.raises(ValueError, match="analysis_storage_limited"):
            refused()
    assert desk.run(finished.id).answer is not None
    press(desk.database, "raw_limited")
    assert desk.questions.start(desk.owner, preview.id)[1].state is RunState.QUEUED


def test_the_authored_replay_has_weather_without_a_network(database: Database) -> None:
    service = WeatherService(PostgresWeatherRepository(database))
    with open_harness(database, weather_service=service) as harness:
        install_fixture(database)
        weather = Weather(harness, database)
        weather.provider.now = REFERENCE_TIME
        weather.add("Replay hill", latitude=45.1, longitude=11.1)
        weather.turn(True)
        weather.keep()
        result = harness.read("/analysis/weather")
        assert result["fixture_mode"] is True
        ahead = [
            item for item in result["facts"] if item["window"]["since"] >= "2026-12-23T12:00:00Z"
        ]
        assert {item["basis"] for item in ahead} == {"forecast"}
        assert {item["weather"]["issued_at"] for item in ahead} == {"2026-12-23T00:00:00Z"}
        assert all(
            item["weather"]["issued_at"] < item["window"]["until"]
            for item in result["facts"]
            if item["basis"] == "forecast"
        )
        assert "reanalysis_later" in result["limitations"]
        # Both ends stand near this place at the end of the replay.
        node = result["nodes"] or harness.read("/analysis/snapshot")["nodes"]
        assert node
