"""Summary responses state stored totals, exact dimensions, and what each bucket covers."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from bunnyui.domain.rollups import FAMILIES, Grain, RollupFamily
from bunnyui.storage.rollups import mark_dirty

from backend.tests.history_api.support import (
    Harness,
    advance_cursor,
    expect_problem,
    forge,
    restore_epoch,
    token_field,
    traverse,
    utc,
    without_marker,
)
from backend.tests.retention.support import (
    DAY,
    NETWORK,
    NEXT_DAY,
    NODE,
    OTHER_NETWORK,
    OTHER_SOURCE,
    SOURCE,
    at,
    compute,
    coverage,
    link,
    loss,
    packet,
    reception,
    settle,
    store,
    telemetry,
)

pytestmark = pytest.mark.integration
COMPUTED = NEXT_DAY + timedelta(hours=12)
SETTLED = NEXT_DAY + timedelta(hours=48)
OTHER_NODE = "meshtastic:other-sender"
RANGE = {"since": utc(DAY), "until": utc(NEXT_DAY)}
SCOPES = tuple(
    (family, scope) for family, definition in FAMILIES.items() for scope in definition.scopes
)


def scoped(scope: str | None) -> dict[str, str]:
    return {"scope": scope} if scope is not None else {}


@pytest.fixture
def summaries(harness: Harness) -> Harness:
    """Summarize one day that has at least one row in every family."""
    store(
        harness.database,
        # One packet, heard by two sources on both sides of an hour boundary.
        packet("crossing"),
        reception("crossing-1", "crossing", at(10.99)),
        reception("crossing-2", "crossing", at(11.01), source_id=OTHER_SOURCE, connection="tcp"),
        packet("else", network_id=OTHER_NETWORK, sender=OTHER_NODE, packet_type="position"),
        reception("else-1", "else", at(11.5)),
        link("measured", at(8), snr_db=7.5, rssi_dbm=-90.0),
        link("unmeasured", at(8.5), evidence="reported_neighbor"),
        telemetry("voltage", "crossing", at(10.99), 4.0),
        telemetry("battery", None, at(11.5), 80.0, metric="battery_level", unit="%"),
        coverage("connected", at(10), at(12), "connected"),
        loss("loss", at(10.5), at(10.75), 3),
    )
    compute(harness.database, COMPUTED)
    return harness


def values(page: dict[str, Any], measure: str) -> dict[str, Any]:
    """Read one measure of an unscoped list by the hour in which its bucket starts."""
    return {item["bucket_start"][11:13]: item["measures"][measure] for item in page["items"]}


def test_each_exact_dimension_selects_only_its_own_rows(summaries: Harness) -> None:
    for grain in Grain:
        for family, scope in SCOPES:
            path, params = f"/statistics/{family.value}", {"grain": grain.value, **scoped(scope)}
            page = summaries.read(path, **RANGE, **params)
            definition = FAMILIES[family]
            assert (page["family"], page["grain"], page["scope"]) == (family, grain, scope)
            assert page["items"] and page["dimensions"] == list(definition.scopes[scope])
            names = [measure["name"] for measure in page["measures"]]
            assert names == [measure.name for measure in definition.measures]
            for item in page["items"]:
                assert list(item["dimensions"]) == page["dimensions"]
                assert set(item["measures"]) == set(names)
            for name in page["dimensions"]:
                for value in {item["dimensions"][name] for item in page["items"]}:
                    selected = summaries.read(path, **RANGE, **params, **{name: value})
                    assert selected["items"] == [
                        item for item in page["items"] if item["dimensions"][name] == value
                    ], (family, grain, name, value)
    # Two dimensions apply together. An absent value selects nothing, and is not an error.
    path = "/statistics/receptions"
    both = summaries.read(path, **RANGE, source_id=SOURCE, sender=NODE)
    assert [item["measures"] for item in both["items"]] == [{"receptions": 1}]
    absent = summaries.read(path, **RANGE, source_id=OTHER_SOURCE, sender=OTHER_NODE)
    assert absent["items"] == [] and len(absent["buckets"]) == 1


def test_distinct_counts_are_marked_and_are_not_the_sum_of_hours(summaries: Harness) -> None:
    path = "/statistics/packets"
    hourly = summaries.read(path, **RANGE, grain="hourly")
    daily = summaries.read(path, **RANGE)
    assert values(hourly, "packets") == {"10": 1, "11": 2}
    assert values(daily, "packets") == {"00": 2}
    assert daily["measures"] == [{"name": "packets", "combination": "distinct", "additive": False}]
    receptions = summaries.read("/statistics/receptions", **RANGE)
    assert receptions["measures"][0]["additive"] is True
    assert sum(item["measures"]["receptions"] for item in receptions["items"]) == 3


def test_unknown_signal_values_stay_unknown_and_loss_is_reported(summaries: Harness) -> None:
    signal = summaries.read("/statistics/signal", **RANGE, evidence="reported_neighbor")
    (measures,) = [item["measures"] for item in signal["items"]]
    assert (measures["samples"], measures["snr_count"], measures["snr_sum"]) == (1, 0, None)
    assert len(measures["snr_bins"]) == 34 and set(measures["snr_bins"]) == {0}
    known = summaries.read(
        "/statistics/signal", **RANGE, evidence="gateway_reported_reception", network_id=NETWORK
    )
    (measures,) = [item["measures"] for item in known["items"]]
    assert (measures["snr_sum"], measures["rssi_min"]) == (7.5, -90.0)
    assert sum(measures["snr_bins"]) == sum(measures["rssi_bins"]) == 1

    page = summaries.read("/statistics/coverage", **RANGE, grain="hourly")
    assert values(page, "dropped_count") == {f"{hour:02}": 3 * (hour == 10) for hour in range(24)}
    completeness = [bucket["completeness"] for bucket in page["buckets"]]
    assert completeness[10] == "loss_recorded" and set(completeness[11:]) == {"complete"}


@pytest.mark.parametrize(
    "family,params",
    [
        ("packets", {"network_id": NETWORK}),
        ("packets", {"scope": "network", "packet_type": "position"}),
        ("packets", {"scope": "sender", "network_id": NETWORK}),
        ("packets", {"scope": "source"}),
        ("active_nodes", {"scope": "network", "sender": NODE}),
        ("telemetry", {"source_id": SOURCE}),
        ("signal", {"protocol": "meshtastic"}),
        ("coverage", {"connection": "mqtt"}),
        # A family without scopes does not have an implied one.
        ("coverage", {"scope": "all"}),
    ],
)
def test_an_unavailable_dimension_is_refused_and_never_estimated(
    harness: Harness, family: str, params: dict[str, str]
) -> None:
    response = harness.get(f"/statistics/{family}", **RANGE, **params)
    expect_problem(response, 422, "statistics_dimension_unavailable")


@pytest.mark.parametrize(
    "params",
    [
        # The path already names the family, and a page has one format.
        {"family": "signal"},
        {"format": "csv"},
        {"scope": "sender", "sender": "null\x00byte"},
        {"scope": "sender", "sender": "x" * 121},
        {"scope": ["all", "network"]},
        {"limit": "0"},
    ],
)
def test_ignored_or_unstorable_selectors_are_refused(
    harness: Harness, params: dict[str, Any]
) -> None:
    expect_problem(harness.get("/statistics/packets", **RANGE, **params), 422, "invalid_request")


def test_ranges_follow_utc_buckets_and_the_bucket_limit(harness: Harness) -> None:
    path = "/statistics/packets"

    def query(since: datetime | str, until: datetime | str, grain: str = "hourly") -> Any:
        edges = [utc(edge) if isinstance(edge, datetime) else edge for edge in (since, until)]
        return harness.get(path, since=edges[0], until=edges[1], grain=grain)

    for grain in Grain:
        longest = query(DAY - 2400 * grain.length, DAY, grain.value)
        assert longest.status_code == 200, longest.text
        buckets = longest.json()["buckets"]
        assert len(buckets) == 2400
        # Consecutive buckets have no gap between them.
        assert [row["until"] for row in buckets[:-1]] == [row["since"] for row in buckets[1:]]
        beyond = query(DAY - 2401 * grain.length, DAY, grain.value)
        expect_problem(beyond, 422, "invalid_statistics_range")

    # A local midnight is a boundary only when it is also a UTC boundary.
    shifted = query("2026-08-03T05:30:00+05:30", "2026-08-04T05:30:00+05:30", "daily")
    assert [row["since"] for row in shifted.json()["buckets"]] == ["2026-08-03T00:00:00Z"]
    for since, until, grain in (
        ("2026-08-03T00:00:00+05:30", "2026-08-04T00:00:00+05:30", "daily"),
        (at(0.5), NEXT_DAY, "hourly"),
        (at(1), NEXT_DAY, "daily"),
        (DAY, DAY, "hourly"),
        (NEXT_DAY, DAY, "hourly"),
        (DAY, NEXT_DAY, "weekly"),
    ):
        expect_problem(query(since, until, grain), 422, "invalid_statistics_range")
    expect_problem(harness.get(path, since=utc(DAY)), 422, "invalid_statistics_range")
    expect_problem(query("2026-08-03T00:00:00", NEXT_DAY), 422, "invalid_time_range")
    expect_problem(query("0001-01-01T00:00:00+05:00", DAY), 422, "invalid_time_range")


def test_missing_empty_outdated_final_and_late_buckets_differ(harness: Harness) -> None:
    database = harness.database

    def read() -> tuple[dict[str, int], list[dict[str, Any]]]:
        page = harness.read("/statistics/receptions", **RANGE, grain="hourly")
        return values(page, "receptions"), page["buckets"]

    totals, buckets = read()
    assert totals == {} and len(buckets) == 24
    # Nothing was recorded for this day yet, which is not the same as zero receptions.
    assert {(row["state"], row["completeness"], row["current"]) for row in buckets} == {
        ("missing", "unknown", False)
    }
    assert all(row["computed_at"] is None for row in buckets)

    store(database, packet("p"), reception("first", "p", at(10)))
    compute(database, COMPUTED)
    totals, buckets = read()
    assert totals == {"10": 1}
    # The other hours have no row, but a computed bucket shows that each one is empty.
    assert {(row["state"], row["completeness"], row["current"]) for row in buckets} == {
        ("open", "complete", True)
    }

    store(database, reception("second", "p", at(10.5)))
    with database.session() as session:
        mark_dirty(session, [at(10.5)])
    totals, buckets = read()
    assert totals == {"10": 1}
    assert [index for index, row in enumerate(buckets) if not row["current"]] == [10]

    settle(database, SETTLED)
    totals, buckets = read()
    assert totals == {"10": 2}
    assert all(row["state"] == "final" and row["current"] for row in buckets)
    assert all(row["finalized_at"] is not None for row in buckets)

    store(database, reception("late", "p", at(10.75)))
    with database.session() as session:
        mark_dirty(session, [at(10.75)])
    totals, buckets = read()
    # The final total excludes the late record, and the bucket says that one exists.
    assert totals == {"10": 2}
    assert [row["late_changes"] for row in buckets] == [int(index == 10) for index in range(24)]


def test_summary_pages_are_complete_for_every_family(summaries: Harness) -> None:
    for family in RollupFamily:
        path = f"/statistics/{family.value}"
        complete = summaries.read(path, **RANGE, grain="hourly")
        paged = traverse(summaries, path, 1, **RANGE, grain="hourly")
        assert paged.items == complete["items"], family
        # Each page describes every bucket, so a client never needs an earlier page for it.
        assert all(page["buckets"] == complete["buckets"] for page in paged.pages)


def test_a_summary_cursor_belongs_to_one_selection_and_restore(summaries: Harness) -> None:
    path = "/statistics/receptions"
    query = {**RANGE, "grain": "hourly"}
    token = summaries.read(path, **query, limit=1)["next_cursor"]
    key = token_field(token, 5)
    foreign = summaries.read("/statistics/telemetry", **query, limit=1)["next_cursor"]
    for changed in (
        {**query, "grain": "daily"},
        {**query, "network_id": NETWORK},
        {**query, "until": utc(at(23))},
    ):
        response = summaries.get(path, **changed, page_cursor=token)
        expect_problem(response, 422, "invalid_page_cursor")
    for altered in (
        foreign,
        # These keys are valid text, but this family has another number of dimensions.
        forge(token, 5, key[:-1]),
        forge(token, 5, [*key, "extra"]),
        forge(token, 5, ["yesterday", *key[1:]]),
        forge(token, 4, None),
        forge(token, 4, ["2000-01-01T00:00:00+00:00", utc(NEXT_DAY)]),
    ):
        response = summaries.get(path, **query, page_cursor=altered)
        expect_problem(response, 422, "invalid_page_cursor")

    advance_cursor(summaries.database)
    later = summaries.read(path, **query, limit=1, page_cursor=token)
    assert later["changed_since_start"] is True
    restore_epoch(summaries.database)
    response = summaries.get(path, **query, page_cursor=token)
    expect_problem(response, 409, "page_epoch_changed")


def test_maintenance_changes_are_visible_without_new_observation_events(summaries: Harness) -> None:
    path, query = "/statistics/receptions", {**RANGE, "grain": "hourly", "limit": 1}
    first = summaries.read(path, **query)
    token = first["next_cursor"]
    assert token and not first["changed_since_start"]
    with summaries.database.session() as session:
        mark_dirty(session, (at(11),))
    compute(summaries.database, COMPUTED + timedelta(minutes=5))
    following = summaries.read(path, **query, page_cursor=token)
    assert following["cursor"] == first["cursor"]
    assert following["changed_since_start"] is True
    if following["next_cursor"]:
        last = summaries.read(path, **query, page_cursor=following["next_cursor"])
        assert last["changed_since_start"] is True


def test_legacy_summary_cursor_keeps_unknown_baseline_on_every_page(summaries: Harness) -> None:
    query = {**RANGE, "grain": "hourly", "limit": 1}
    path = "/statistics/coverage"
    first = summaries.read(path, **query)
    assert first["changed_since_start"] is False
    second = summaries.read(path, **query, page_cursor=without_marker(first["next_cursor"]))
    third = summaries.read(path, **query, page_cursor=second["next_cursor"])
    assert second["changed_since_start"] is True
    assert third["changed_since_start"] is True
    assert token_field(second["next_cursor"], 6) == token_field(third["next_cursor"], 6)
