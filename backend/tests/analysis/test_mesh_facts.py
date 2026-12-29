"""Facts over PostgreSQL evidence, with authored records and exact expected values."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import RadioHealth, SourceHealth
from bunnyui.domain.workspace import MQTT_HOP, TimeRange, WorkspaceFilters, WorkspaceQuery
from bunnyui.services.sources import SourceService
from bunnyui.storage import analytics, source_runtime
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import CommittedWork, RuntimeState
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.retention_tables import MaintenanceStateRow
from bunnyui.storage.rollup_tables import RollupBucketRow
from bunnyui.storage.source_settings import retire_settings_history
from bunnyui.storage.source_tables import (
    NetworkRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceGenerationRow,
    SourceHealthRow,
    SourceSettingsRow,
)
from bunnyui.storage.sources import PostgresSourceRepository, health_view
from sqlalchemy import select, update

from backend.tests.data.test_migrations import empty_schema
from backend.tests.direct.test_runtime import SOURCE as RADIO
from backend.tests.direct.test_runtime import project, seed
from backend.tests.history_api.support import (
    Harness,
    expect_problem,
    node_row,
    open_harness,
    source_row,
)
from backend.tests.retention.support import (
    DAY,
    NETWORK,
    NODE,
    OTHER_SOURCE,
    RECEIVER,
    SOURCE,
    link,
    loss,
    packet,
    reception,
    store,
)

pytestmark = pytest.mark.integration
HOUR = timedelta(hours=1)
ROUTES = (
    "/analysis/snapshot",
    f"/analysis/links?transmitter={NODE}&receiver={RECEIVER}",
    "/analysis/comparison",
    "/analysis/changes",
    "/analysis/patterns",
)


def at(hour: float) -> datetime:
    return DAY + hour * HOUR


def period(since: float, until: float) -> dict[str, str]:
    return {"since": at(since).isoformat(), "until": at(until).isoformat()}


def configuration(id: str) -> SourceConfigurationRow:
    return SourceConfigurationRow(
        id=id, network_id=NETWORK, revision=1, client_id=id, settings={}, kind="mqtt"
    )


def collected(source: str, since: float, until: float, state: str) -> SourceCoverageRow:
    return SourceCoverageRow(
        id=str(uuid4()),
        source_id=source,
        kind="timeline",
        since=at(since),
        until=at(until),
        state=state,
        note="Fictional coverage",
        dropped_count=0,
    )


def settings(
    source: str, since: float, preset: str | None, radio: str = "!1", key: str | None = "key"
) -> SourceSettingsRow:
    return SourceSettingsRow(
        source_id=source,
        since=at(since),
        radio_id=radio,
        settings=preset,
        settings_key=f"{preset} {key}" if key is not None else None,
    )


def install(database: Database, *rows: object) -> None:
    with database.session() as session:
        session.add(NetworkRow(id=NETWORK, name="Fictional", protocol="meshtastic"))
        session.add_all([source_row(SOURCE), source_row(OTHER_SOURCE)])
        session.flush()
        session.add_all([configuration(SOURCE), configuration(OTHER_SOURCE)])
        session.add_all([node_row(NODE, "Ridge"), node_row(RECEIVER, "Valley")])
    store(database, *rows)


def values(result: dict[str, Any], metric: str, **subject: str) -> list[float]:
    return [
        item["value"]
        for item in result["facts"]
        if item["metric"] == metric
        and all(item["subject"][name] == value for name, value in subject.items())
    ]


def links(count: int, first: float, snr: float | None, **changes: Any) -> Iterable[Any]:
    return [
        link(f"{uuid4()}", at(first + index / 2), snr_db=snr, **changes) for index in range(count)
    ]


def test_copies_of_one_packet_are_one_packet(harness: Harness) -> None:
    install(
        harness.database,
        packet("one"),
        reception("one-a", "one", at(1)),
        reception("one-b", "one", at(1.01)),
        reception("one-c", "one", at(1.02), source_id=OTHER_SOURCE),
        reception("one-d", "one", at(1.03), ingest_class="retained", counts_as_traffic=False),
        packet("two", sender=RECEIVER),
        reception("two-a", "two", at(2)),
        *links(5, 1, 0.0),
        # Nobody heard a hop over MQTT, so it is no second direction.
        *links(5, 1, None, evidence=MQTT_HOP, transmitter=RECEIVER, receiver=NODE),
        collected(SOURCE, 0, 12, "connected"),
        collected(SOURCE, 12, 24, "gap"),
        loss("loss", at(3), at(3.5), 4),
    )
    result = harness.read("/analysis/snapshot", **period(0, 24))
    whole = [item for item in result["facts"] if not any(item["subject"].values())]
    assert {item["metric"]: item["value"] for item in whole} == {
        "nodes_heard": 2,
        "logical_packets": 2,
        "receptions": 4,
        "excluded_observations": 1,
        "link_directions": 1,
    }
    # The loss overlays half an hour of the connected time.
    assert values(result, "collection_share", source_id=SOURCE) == [round(11.5 / 24, 4)]
    assert values(result, "reception_rate", source_id=SOURCE) == [round(3 / 11.5, 2)]
    # This source never reported its state, so its receptions give no rate.
    assert values(result, "reception_rate", source_id=OTHER_SOURCE) == []
    assert [row["dropped"] for row in result["coverage"]] == [4, 0]
    assert {"collection_gaps", "observations_lost", "observed_only"} <= set(result["limitations"])
    assert len(result["limitation_notes"]) == len(result["limitations"])
    assert any("may still be active" in note for note in result["limitation_notes"])
    assert {item["name"] for item in result["nodes"]} == {"Ridge", "Valley"}


def test_a_one_way_link_has_no_value_in_the_other_direction(harness: Harness) -> None:
    install(
        harness.database,
        *links(6, 1, 0.0),
        *links(6, 5, None, evidence=MQTT_HOP, transmitter=RECEIVER, receiver=NODE),
        settings(SOURCE, -1, "LONG_FAST"),
    )
    result = harness.read("/analysis/links", transmitter=NODE, receiver=RECEIVER, **period(0, 24))
    (samples, median) = result["facts"]
    assert (samples["metric"], samples["value"]) == ("link_samples", 6)
    assert (median["metric"], median["value"], median["sample_count"]) == ("snr_median", 0.0, 6)
    subject = median["subject"]
    assert (subject["transmitter"], subject["receiver"]) == (NODE, RECEIVER)
    assert subject["settings"] == "LONG_FAST"
    (series,) = result["series"]
    assert [point["value"] for point in series["points"][:6]] == [None, 0.0, 0.0, 0.0, None, None]
    assert "settings_unrecorded" not in result["limitations"]
    empty = harness.read("/analysis/links", transmitter=RECEIVER, receiver=NODE, **period(4, 24))
    assert empty["facts"] == empty["series"] == []


def test_a_changed_setting_separates_the_periods(harness: Harness) -> None:
    install(
        harness.database,
        *links(6, 1, 8.0),
        *links(6, 25, 2.0),
        *links(6, 1, 8.0, source_id=OTHER_SOURCE),
        *links(6, 25, 5.0, source_id=OTHER_SOURCE),
        settings(SOURCE, -1, "LONG_FAST"),
        settings(SOURCE, 24, "SHORT_FAST"),
        settings(OTHER_SOURCE, -1, "LONG_FAST"),
    )
    result = harness.read("/analysis/comparison", **period(24, 48))
    assert values(result, "snr_change", source_id=OTHER_SOURCE) == [-3.0]
    assert values(result, "snr_change", source_id=SOURCE) == []
    excluded = {
        (item["reason"], item["subject"]["source_id"], item["metric"])
        for item in result["exclusions"]
    }
    assert ("settings_changed", SOURCE, "snr_change") in excluded
    changes = harness.read("/analysis/changes", **period(24, 48))
    assert [
        (item["kind"], item["before"], item["after"])
        for item in changes["events"]
        if item["subject"]["source_id"] == SOURCE and item["kind"] == "settings_changed"
    ] == [("settings_changed", "LONG_FAST", "SHORT_FAST")]


def test_another_frequency_under_the_same_preset_is_a_change(harness: Harness) -> None:
    install(
        harness.database,
        *links(6, 1, 8.0),
        *links(6, 25, 2.0),
        settings(SOURCE, -1, "LONG_FAST", key="secret-one"),
        settings(SOURCE, 24, "LONG_FAST", key="secret-two"),
        *links(6, 1, 8.0, source_id=OTHER_SOURCE),
        *links(6, 25, 5.0, source_id=OTHER_SOURCE),
        # Both periods use the same custom settings.
        settings(OTHER_SOURCE, -1, None, key="secret-custom"),
    )
    result = harness.read("/analysis/comparison", **period(24, 48))
    assert values(result, "snr_change", source_id=SOURCE) == []
    assert values(result, "snr_change", source_id=OTHER_SOURCE) == [-3.0]
    assert "settings_unrecorded" not in result["limitations"]
    changes = harness.read("/analysis/changes", **period(24, 48))
    assert [
        (item["subject"]["source_id"], item["before"], item["after"])
        for item in changes["events"]
        if item["kind"] == "settings_changed"
    ] == [(SOURCE, "LONG_FAST", "LONG_FAST")]
    history = harness.read("/analysis/links", transmitter=NODE, receiver=RECEIVER, **period(0, 48))
    assert values(history, "snr_median", source_id=SOURCE) == [8.0, 2.0]
    for shown in (result, changes, history):
        assert "secret" not in str(shown) and "key" not in str(shown)


def test_a_replaced_radio_splits_a_link_between_other_nodes(harness: Harness) -> None:
    neighbor = {"evidence": "reported_neighbor"}
    rows = (
        row
        for hour in (1, 25)
        for index in range(6)
        for row in links(1, hour + index, float(index + hour), **neighbor)
    )
    install(
        harness.database,
        *rows,
        settings(SOURCE, -1, "LONG_FAST", "!1"),
        settings(SOURCE, 24, "LONG_FAST", "!2"),
    )
    result = harness.read("/analysis/comparison", **period(24, 48))
    assert values(result, "snr_change") == []
    assert "settings_changed" in {
        item["reason"] for item in result["exclusions"] if item["metric"] == "snr_change"
    }
    # The radio itself never appears in a result.
    assert "!2" not in str(result)


def requests(
    database: Database, *states: str, operation: str = "traceroute", first: int = 1
) -> None:
    """Store one request to NODE for each state, an hour apart. A queued one never left."""
    with database.session() as session:
        epoch = session.scalars(select(RuntimeState.epoch)).one()
        for index, state in enumerate(states):
            sent = state != "queued"
            session.add(
                CommandRow(
                    id=f"{operation}-{index}",
                    epoch=epoch,
                    request_key=f"{operation}-{index}",
                    fingerprint="0" * 64,
                    actor_id="fixture",
                    source_id=SOURCE,
                    network_id=NETWORK,
                    physical_id="!87654321",
                    target_id="!12345678",
                    operation=operation,
                    request={},
                    state=state,
                    changed_at=at(2),
                    evidence=[],
                    packet_id=first + index if sent else None,
                    dispatch_generation=1 if sent else None,
                    dispatch_hop_limit=3 if sent else None,
                    dispatched_at=at(1 + index) if sent else None,
                )
            )


def test_only_dispatched_requests_make_a_reply_rate(harness: Harness) -> None:
    install(harness.database)
    requests(harness.database, "completed", "no_response", "queued", "no_response")
    # An acknowledgment completes a message, but nobody asked for a reply.
    requests(harness.database, "completed", operation="direct_text", first=9)
    result = harness.read("/analysis/snapshot", **period(0, 24))
    (rate,) = [item for item in result["facts"] if item["metric"] == "response_rate"]
    assert (rate["value"], rate["denominator"], rate["subject"]["node_id"]) == (0.3333, 3, NODE)
    assert values(harness.read("/analysis/snapshot", **period(5, 24)), "response_rate") == []


@pytest.mark.parametrize(
    "filters",
    [
        {},
        {"source": "source-local"},
        {"connection": "mqtt"},
        {"evidence": "relayed_reception"},
        {"watched": "true"},
        {"search": "a"},
    ],
    ids=lambda value: next(iter(value), "all"),
)
def test_totals_equal_the_workspace(replay: Harness, filters: dict[str, str]) -> None:
    options = replay.read("/workspace")["options"] if "source" in filters else None
    if options is not None:
        filters = {"source": options["sources"][0]["id"]}
    shown = replay.read("/workspace", **filters)
    result = replay.read("/analysis/snapshot", **filters)
    assert result["fixture_mode"] is True
    statistics = shown["statistics"]
    scope = {"source_id": filters["source"]} if "source" in filters else {}
    for metric, name in (
        ("logical_packets", "logical_packets"),
        ("receptions", "receptions"),
        ("excluded_observations", "excluded_observations"),
    ):
        assert values(result, metric, **scope)[0] == statistics[name], name
    directions = {(item["transmitter"], item["receiver"]) for item in shown["links"]}
    assert values(result, "link_directions", **scope) == [len(directions)]


def test_equal_data_gives_equal_facts(replay: Harness) -> None:
    for path in ROUTES[2:]:
        first, second = replay.read(path), replay.read(path)
        assert first == second


def test_a_copy_without_a_live_sender_is_a_packet_and_not_a_heard_node(harness: Harness) -> None:
    install(
        harness.database,
        packet("live", sender=RECEIVER),
        reception("live", "live", at(20)),
        packet("shared"),
        reception("shared", "shared", at(30), updates_sender_last_heard=False),
        *(collected(SOURCE, day * 24, day * 24 + 24, "connected") for day in (0, 1)),
    )
    result = harness.read("/analysis/snapshot", **period(24, 48))
    assert values(result, "nodes_heard") == [0]
    assert values(result, "logical_packets", node_id=NODE) == [1]
    events = harness.read("/analysis/changes", **period(24, 48))["events"]
    assert "node_appeared" not in {item["kind"] for item in events}


def test_a_rate_counts_only_the_confirmed_collection(harness: Harness) -> None:
    install(
        harness.database,
        *(packet(f"p{index}") for index in range(8)),
        *(
            reception(f"r{index}", f"p{index}", at(0.5 + index / 4), receiver=None)
            for index in range(8)
        ),
        collected(SOURCE, 0, 1, "connected"),
        collected(SOURCE, 1, 2, "unknown"),
    )
    result = harness.read("/analysis/snapshot", **period(0, 3))
    assert values(result, "receptions")[0] == 8
    [rate] = [item for item in result["facts"] if item["metric"] == "reception_rate"]
    assert (rate["value"], rate["sample_count"], rate["denominator"]) == (2.0, 2, 3600)


def test_another_gateway_of_one_source_allows_no_rate_change(harness: Harness) -> None:
    install(
        harness.database,
        *(packet(f"p{index}") for index in range(4)),
        reception("a", "p0", at(1)),
        reception("b", "p1", at(25), receiver=NODE),
        reception("c", "p2", at(1), source_id=OTHER_SOURCE),
        reception("d", "p3", at(25), source_id=OTHER_SOURCE),
        # Each of these two receivers was also heard in the other period, in unknown time.
        packet("p4"),
        packet("p5"),
        reception("e", "p4", at(23.5), receiver=NODE),
        reception("f", "p5", at(47.5)),
        *(
            collected(source, since, since + 23, "connected")
            for source in (SOURCE, OTHER_SOURCE)
            for since in (0, 24)
        ),
    )
    result = harness.read("/analysis/comparison", **period(24, 48))
    assert values(result, "reception_rate", source_id=SOURCE) == [0.04, 0.04]
    assert values(result, "reception_rate_change") == [0.0]
    assert [
        (item["reason"], item["subject"]["source_id"])
        for item in result["exclusions"]
        if item["metric"] == "reception_rate_change"
    ] == [("receivers_changed", SOURCE)]


def test_a_period_without_known_collection_has_no_share(harness: Harness) -> None:
    install(harness.database, collected(SOURCE, 0, 24, "gap"))
    result = harness.read("/analysis/snapshot", **period(0, 24))
    assert values(result, "collection_share") == [0.0]
    assert values(result, "collection_share", source_id=SOURCE) == [0.0]
    # Less than one second is no time that anything can be measured against.
    short = harness.get("/analysis/snapshot", **period(1, 1 + 0.5 / 3600))
    assert short.status_code == 200
    assert values(short.json(), "collection_share") == []


def test_a_network_filter_leaves_out_the_sources_of_other_networks(harness: Harness) -> None:
    install(
        harness.database,
        packet("one"),
        reception("one", "one", at(1)),
        collected(SOURCE, 0, 48, "connected"),
        collected(OTHER_SOURCE, 0, 20, "connected"),
        collected(OTHER_SOURCE, 20, 48, "gap"),
    )
    with harness.database.session() as session:
        session.add(NetworkRow(id="elsewhere", name="Elsewhere", protocol="meshtastic"))
        session.flush()
        session.execute(
            update(SourceConfigurationRow)
            .values(network_id="elsewhere")
            .where(SourceConfigurationRow.id == OTHER_SOURCE)
        )

    def shown(path: str, **filters: str) -> set[str]:
        result = harness.read(path, **filters, **period(24, 48))
        return {
            row["source_id"]
            for row in (*result["coverage"], *(item["subject"] for item in result["events"]))
        } - {None}

    for path in ("/analysis/snapshot", "/analysis/changes"):
        assert shown(path) == {SOURCE, OTHER_SOURCE}
        assert shown(path, network=NETWORK) == {SOURCE}
    # It belonged to this network until noon of the second day, so that day still includes it.
    with harness.database.session() as session:
        session.add_all(
            SourceGenerationRow(
                source_id=OTHER_SOURCE,
                generation=number,
                network_id=network,
                revision=number,
                started_at=at(hour),
            )
            for number, network, hour in ((1, NETWORK, -5), (2, "elsewhere", 36))
        )
    assert shown("/analysis/snapshot", network=NETWORK) == {SOURCE, OTHER_SOURCE}
    original = harness.read("/analysis/snapshot", network=NETWORK, **period(24, 48))
    assert [
        row["gap_seconds"] for row in original["coverage"] if row["source_id"] == OTHER_SOURCE
    ] == [12 * 3600]
    later = harness.read("/analysis/snapshot", network=NETWORK, **period(40, 48))
    assert [row["source_id"] for row in later["coverage"]] == [SOURCE]
    # The present configuration does not move the time before into the other network.
    for since, until, expected in ((20, 30, set[str]()), (30, 48, {OTHER_SOURCE})):
        result = harness.read("/analysis/changes", network="elsewhere", **period(since, until))
        assert {row["source_id"] for row in result["coverage"]} == expected
        assert {item["subject"]["source_id"] for item in result["events"]} <= expected
        if expected:
            [row] = result["coverage"]
            assert row["gap_seconds"] == 12 * 3600


def test_a_new_source_does_not_change_the_usual_pattern(harness: Harness) -> None:
    rows: list[Any] = []
    for index in range(5 * 24):
        id = f"steady-{index}"
        rows += [packet(id), reception(id, id, at(index + 0.25))]
    for index in range(30):
        id = f"burst-{index}"
        rows += [
            packet(id),
            reception(id, id, at(100 + index / 100), source_id=OTHER_SOURCE),
        ]
    install(
        harness.database,
        *rows,
        collected(SOURCE, 0, 120, "connected"),
        collected(OTHER_SOURCE, 96, 120, "connected"),
    )
    result = harness.read("/analysis/patterns", **period(0, 120))
    assert {point["value"] for point in result["series"][0]["points"]} == {1.0}
    assert values(result, "packets_in_hour") == []


def test_packets_fall_into_the_hours_of_the_local_clock(harness: Harness) -> None:
    rows: list[Any] = []
    for day in range(5):
        # In Kolkata these are 05:45 and 06:15 on each day.
        for hour, count in ((0.25, 1), (0.75, 3)):
            for index in range(count):
                id = f"{day}-{hour}-{index}"
                rows += [packet(id), reception(id, id, at(day * 24 + hour))]
    install(harness.database, *rows, collected(SOURCE, -1, 121, "connected"))
    result = harness.read("/analysis/patterns", time_zone="Asia/Kolkata", **period(-1, 120))
    shape = [point["value"] for point in result["series"][0]["points"]]
    assert shape[4:8] == [0.0, 1.0, 3.0, 0.0]


def test_a_cached_report_from_before_the_window_is_no_new_sample(harness: Harness) -> None:
    neighbor = {"evidence": "reported_neighbor"}
    install(
        harness.database,
        *links(1, 23, 4.0, **neighbor),
        *links(1, 24.5, 4.0, **neighbor),
        *(row for index in range(4) for row in links(1, 26 + index, 5.0 + index, **neighbor)),
        collected(SOURCE, 0, 48, "connected"),
    )
    result = harness.read("/analysis/links", transmitter=NODE, receiver=RECEIVER, **period(24, 48))
    assert values(result, "link_samples") == [4]
    assert values(result, "snr_median") == [6.5]


def test_the_start_of_a_window_does_not_decide_what_counts(harness: Harness) -> None:
    neighbor = {"evidence": "reported_neighbor"}
    # One value every six hours for five days, while a cache can hold it for twelve hours.
    rows = [row for index in range(21) for row in links(1, 6 * index, 4.0, **neighbor)]
    # Another link of the same reporter keeps its own count.
    pairs = [{"source": OTHER_SOURCE, "connection": "mqtt"}]
    rows += links(1, 72, 4.0, **neighbor, source_id=OTHER_SOURCE, delivery_pairs=pairs)
    install(harness.database, *rows)

    def counted(since: float, until: float = 121) -> list[float]:
        result = harness.read(
            "/analysis/links",
            transmitter=NODE,
            receiver=RECEIVER,
            source=SOURCE,
            **period(since, until),
        )
        return values(result, "link_samples")

    # New samples stand at 0, 18, 36, 54, 72, 90, and 108 hours.
    assert counted(0) == [7]
    assert counted(60) == [3]
    assert counted(72, 78) == [1]
    assert counted(78, 84) == [0]
    with harness.database.session() as session:
        session.execute(update(MaintenanceStateRow).values(detail_floor=at(3)))
    # Now the first known report, at 6 hours, can repeat a removed one: 24, 42, 60, 78, 96, 114.
    assert counted(3) == [6]
    assert counted(60) == [4]


def test_a_cached_value_alone_is_no_new_link(harness: Harness) -> None:
    neighbor = {"evidence": "reported_neighbor", "report_interval_seconds": 24 * 3600}
    install(
        harness.database,
        *links(1, -10, 4.0, **neighbor),
        *links(1, 26, 4.0, **neighbor),
        collected(SOURCE, -24, 48, "connected"),
    )

    def appeared() -> list[float]:
        result = harness.read("/analysis/changes", **period(24, 48))
        return [item["amount"] for item in result["events"] if item["kind"] == "link_appeared"]

    assert appeared() == []
    store(harness.database, *links(1, 30, 6.0, **neighbor))
    assert appeared() == [1]


def test_a_change_at_the_start_of_a_window_is_shown(harness: Harness) -> None:
    install(
        harness.database,
        *links(1, 24, 4.0),
        settings(SOURCE, 0, "LONG_FAST"),
        settings(SOURCE, 24, "SHORT_FAST"),
    )
    shown = harness.read("/analysis/links", transmitter=NODE, receiver=RECEIVER, **period(24, 48))
    assert [(item["kind"], item["before"], item["after"]) for item in shown["events"]] == [
        ("settings_changed", "LONG_FAST", "SHORT_FAST")
    ]
    assert {item["subject"]["settings"] for item in shown["facts"]} == {"SHORT_FAST"}


def test_two_radios_with_equal_values_are_two_facts(harness: Harness) -> None:
    install(
        harness.database,
        *links(4, 1, 4.0),
        *links(4, 3, 4.0),
        settings(SOURCE, -1, "LONG_FAST", "!first"),
        settings(SOURCE, 3, "LONG_FAST", "!second"),
    )
    link = {"transmitter": NODE, "receiver": RECEIVER}
    shown = harness.read("/analysis/links", **link, **period(0, 6))
    # Both groups have the same number of samples, the same median, and the same preset.
    for metric in ("link_samples", "snr_median"):
        found = [item for item in shown["facts"] if item["metric"] == metric]
        assert [item["subject"]["setup"] for item in found] == [1, 2]
        assert len({item["id"] for item in found}) == 2
    assert [item["subject"]["setup"] for item in shown["series"]] == [1, 2]
    assert "!first" not in str(shown) and "!second" not in str(shown)
    # A single radio needs no number.
    single = harness.read("/analysis/links", **link, **period(0, 3))
    assert {item["subject"]["setup"] for item in single["facts"]} == {None}


def test_old_settings_do_not_count_against_a_recent_window(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(analytics, "MAX_SETTINGS", 3)
    install(
        harness.database,
        *(settings(SOURCE, hour, f"OLD_{hour}") for hour in range(-20, 0)),
        settings(SOURCE, 5, "LONG_FAST"),
        settings(SOURCE, 30, "SHORT_FAST"),
        *links(2, 1, 4.0),
    )

    def changed() -> list[tuple[str, str]]:
        result = harness.read("/analysis/changes", **period(24, 48))
        return [
            (item["before"], item["after"])
            for item in result["events"]
            if item["kind"] == "settings_changed"
        ]

    assert changed() == [("LONG_FAST", "SHORT_FAST")]
    shown = harness.read("/analysis/links", transmitter=NODE, receiver=RECEIVER, **period(1, 4))
    assert {item["subject"]["settings"] for item in shown["facts"]} == {"OLD_-1"}
    with harness.database.session() as session:
        assert retire_settings_history(session, 100) == 0
        session.execute(update(MaintenanceStateRow).values(detail_floor=at(0)))
        assert retire_settings_history(session, 15) == 15
        assert retire_settings_history(session, 100) == 4
        left = session.scalars(select(SourceSettingsRow.settings).order_by(SourceSettingsRow.since))
        assert list(left) == ["OLD_-1", "LONG_FAST", "SHORT_FAST"]
    assert changed() == [("LONG_FAST", "SHORT_FAST")]


# Settings that a radio reports


def test_only_a_change_of_a_verified_radio_is_recorded(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    repository = seed(database, 9)
    base = utc_now() + timedelta(seconds=1)
    generation = repository.start_generation(RADIO, 2)

    def report(
        seconds: int,
        state: str,
        preset: str | None,
        key: str | None,
        radio: str = "!00000001",
        *,
        probing: bool = False,
    ) -> None:
        monkeypatch.setattr(source_runtime, "utc_now", lambda: base + timedelta(seconds=seconds))
        health = SourceHealth(
            state=state,
            radio_verified_at=base,
            radio_node_id=radio,
            radio_modem_preset=preset,
            probe_active=probing,
        )
        assert repository.health(generation, RadioHealth.of(health, key))
        project(database)

    report(0, "connected", "LONG_FAST", None)
    report(10, "connected", "LONG_FAST", "one")
    report(20, "connected", "LONG_FAST", "one")
    # A radio that is not connected states nothing about its settings.
    report(30, "upstream_unavailable", None, None)
    # A probe reads them again, so they are not complete before its end.
    report(35, "connected", None, None, probing=True)
    report(40, "connected", "LONG_FAST", "one")
    report(50, "connected", "LONG_FAST", "two")
    report(60, "connected", None, "three")
    report(70, "connected", None, "three", "!00000002")
    with database.session() as session:
        rows = session.scalars(select(SourceSettingsRow).order_by(SourceSettingsRow.since))
        assert [
            ((row.since - base).total_seconds(), row.settings, row.settings_key, row.radio_id)
            for row in rows
        ] == [
            (0, "LONG_FAST", None, "!00000001"),
            (10, "LONG_FAST", "one", "!00000001"),
            (50, "LONG_FAST", "two", "!00000001"),
            (60, None, "three", "!00000001"),
            (70, None, "three", "!00000002"),
        ]
        # The health of a source, which the screens show, never contains the key.
        shown = session.get(SourceHealthRow, RADIO)
        assert shown is not None and "radio_settings_key" not in shown.payload
        assert not hasattr(health_view(shown), "radio_settings_key")


def test_only_a_reported_stop_is_a_stop_of_the_collection(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Follow three silent times of a source from its reports to the calculated facts."""
    repository = seed(database, 9)
    base = utc_now() - timedelta(hours=2)
    generation = repository.start_generation(RADIO, 2)
    with database.session() as session:
        # The source was configured shortly before its first report.
        session.execute(update(CommittedWork).values(created_at=base - timedelta(minutes=1)))

    def report(since: int, until: int, state: str) -> None:
        for minute in range(since, until + 1):
            moment = base + timedelta(minutes=minute)
            monkeypatch.setattr(source_runtime, "utc_now", lambda now=moment: now)
            health = SourceHealth(
                state=state,  # pyright: ignore[reportArgumentType]
                radio_verified_at=moment if state == "connected" else None,
                radio_node_id="!00000001",
                radio_modem_preset="LONG_FAST",
            )
            assert repository.health(generation, RadioHealth.of(health, "local-key"))
        project(database)

    report(0, 10, "connected")
    report(11, 20, "upstream_unavailable")
    # The collector sends nothing for ten minutes, and nobody knows why.
    report(21, 30, "connected")
    report(40, 50, "connected")
    store(database)
    window = {
        "since": base.isoformat(),
        "until": (base + timedelta(minutes=60)).isoformat(),
    }
    service = SourceService(PostgresSourceRepository(database), None)
    with open_harness(database, source_service=service) as harness:
        changes = harness.read("/analysis/changes", **window)
        shown = [harness.get(path) for path in ("/direct/sources", "/workspace")]
    stops = [item for item in changes["events"] if item["kind"] == "collection_stopped"]
    assert [(datetime.fromisoformat(item["at"]) - base, item["amount"]) for item in stops] == [
        (timedelta(minutes=11), round(10 / 60, 2))
    ]
    [row] = [item for item in changes["coverage"] if item["source_id"] == RADIO]
    assert (row["connected_seconds"], row["gap_seconds"], row["unknown_seconds"]) == (
        30 * 60,
        10 * 60,
        # The missing heartbeat, and the time after the last report.
        20 * 60,
    )
    with database.session() as session:
        assert list(session.scalars(select(SourceSettingsRow.settings_key))) == ["local-key"]
    # The key of the settings stays in the database.
    for reply in shown:
        assert reply.status_code == 200 and RADIO in reply.text
        assert "local-key" not in reply.text and "settings_key" not in reply.text


def test_an_update_corrects_stops_that_nobody_reported(database: Database) -> None:
    missing = collected(SOURCE, 1.5, 2.5, "gap")
    missing.note = "Collector heartbeat missing; observation coverage is unknown."

    def bucket(grain: str, hour: float, state: str) -> RollupBucketRow:
        final = state == "final"
        return RollupBucketRow(
            version=1,
            grain=grain,
            bucket_start=at(hour),
            revision=1,
            computed_revision=1,
            state=state,
            completeness="complete" if final else None,
            finalized_at=at(48) if final else None,
            late_changes=0,
        )

    with empty_schema(database) as (candidate, _):
        migrate(candidate, "20261225_19")
        install(
            candidate,
            missing,
            collected(SOURCE, 3, 4, "gap"),
            *(bucket("hourly", hour, "open") for hour in (0, 1, 3)),
            bucket("hourly", 2, "final"),
            bucket("daily", 0, "open"),
            bucket("daily", 24, "open"),
        )
        migrate(candidate)
        with candidate.session() as session:
            rows = session.scalars(select(SourceCoverageRow).order_by(SourceCoverageRow.since))
            assert [row.state for row in rows] == ["unknown", "gap"]
            changed = session.scalars(
                select(RollupBucketRow)
                .where(RollupBucketRow.revision == 2)
                .order_by(RollupBucketRow.grain, RollupBucketRow.bucket_start)
            )
            assert [(row.grain, row.bucket_start) for row in changed] == [
                ("daily", at(0)),
                ("hourly", at(1)),
            ]


# Requests and access


def test_every_route_needs_both_permissions(replay: Harness) -> None:
    analyst = replay.credential("analysis:use", "observe:read")
    others = (
        replay.credential("analysis:use"),
        replay.credential("observe:read"),
        replay.credential("admin", "analysis:cloud", "messages:read"),
    )
    nodes = replay.read("/workspace")["nodes"]
    link_route = f"/analysis/links?transmitter={nodes[0]['id']}&receiver={nodes[1]['id']}"
    for path in (link_route, *(route for route in ROUTES if "links" not in route)):
        assert replay.get(path, analyst).status_code == 200, path
        for headers in others:
            expect_problem(replay.get(path, headers), 403, "permission_denied")
    replay.client.cookies.clear()
    for route in ROUTES:
        expect_problem(replay.get(route), 401, "authentication_required")


def test_unusable_requests_have_a_plain_reason(harness: Harness) -> None:
    install(harness.database)
    day = period(24, 48)
    for path, parameters, code in (
        ("/analysis/snapshot", {"limit": "5"}, "invalid_request"),
        ("/analysis/snapshot", {"model": "any"}, "invalid_request"),
        ("/analysis/snapshot", {"since": day["since"]}, "invalid_time_range"),
        ("/analysis/snapshot", {"node": "node-unknown"}, "invalid_workspace_filter"),
        ("/analysis/snapshot", period(-800, 0), "invalid_time_range"),
        (
            "/analysis/snapshot",
            {"since": "2126-01-01T00:00:00Z", "until": "2126-01-02T00:00:00Z"},
            "window_after_cutoff",
        ),
        ("/analysis/links", day, "invalid_link"),
        ("/analysis/links", {"transmitter": NODE, "receiver": NODE}, "invalid_link"),
        (
            "/analysis/links",
            {"transmitter": NODE, "receiver": "node-unknown"},
            "invalid_workspace_filter",
        ),
        (
            "/analysis/comparison",
            {**day, "baseline_since": day["since"], "baseline_until": day["until"]},
            "invalid_baseline",
        ),
        ("/analysis/comparison", {**day, "baseline_since": day["since"]}, "invalid_time_range"),
        ("/analysis/patterns", {"cycle": "month"}, "invalid_request"),
        ("/analysis/patterns", {"time_zone": "Mars/Base"}, "invalid_time_zone"),
    ):
        expect_problem(harness.get(path, **parameters), 422, code)


def test_retired_detail_is_not_an_empty_period(harness: Harness) -> None:
    install(harness.database)
    with harness.database.session() as session:
        session.execute(update(MaintenanceStateRow).values(detail_floor=at(24)))
    expect_problem(
        harness.get("/analysis/snapshot", **period(0, 48)), 409, "detail_history_expired"
    )
    # The compared earlier period has retired, even though the window has not.
    expect_problem(
        harness.get("/analysis/comparison", **period(24, 48)), 409, "detail_history_expired"
    )
    assert harness.get("/analysis/snapshot", **period(24, 48)).status_code == 200


def test_the_same_selection_as_the_workspace(harness: Harness) -> None:
    install(
        harness.database,
        packet("one"),
        reception("a", "one", at(1)),
        packet("two", sender=RECEIVER, destination=NODE),
        reception("b", "two", at(2), source_id=OTHER_SOURCE, receiver=NODE),
        *links(3, 1, 4.0),
    )
    repository = PostgresObservationRepository(harness.database)
    window = TimeRange(at(0), at(24))
    for filters in (
        WorkspaceFilters(),
        WorkspaceFilters(source=OTHER_SOURCE),
        WorkspaceFilters(node=NODE),
        WorkspaceFilters(search="valley"),
    ):
        shown = repository.read_workspace(WorkspaceQuery(filters, window)).statistics
        parameters = {
            name: value
            for name in ("source", "node", "search")
            if (value := getattr(filters, name))
        }
        result = harness.read("/analysis/snapshot", **parameters, **period(0, 24))
        totals = {item["metric"]: item["value"] for item in reversed(result["facts"])}
        assert (totals["logical_packets"], totals["receptions"]) == (
            shown.logical_packets,
            shown.receptions,
        )
