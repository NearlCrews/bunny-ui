"""A detail traversal reports maintenance changes, although maintenance publishes no event."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.storage.database import Database
from bunnyui.storage.retention import (
    REDUCED_DUPLICATES_NOTE,
    TEMPORARY_DUPLICATES_NOTE,
    bump_detail_revision,
    prune,
)

from backend.tests.history_api.support import (
    Harness,
    expect_problem,
    forge,
    token_field,
    utc,
    without_marker,
)
from backend.tests.maintenance_ingestion.support import press
from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, seed
from backend.tests.pressure_correctness.test_reduction import (
    DUPLICATES,
    SETTLED,
    copy,
    finish,
    notes,
)
from backend.tests.retention.support import release_request
from backend.tests.retention.test_pruning import run

pytestmark = pytest.mark.integration
PERIOD = {"since": utc(NOW - timedelta(hours=1)), "until": utc(NOW + timedelta(hours=1))}
TRAFFIC = "/workspace/traffic"


class Interrupted(Exception):
    """A failure after maintenance has written, and before its transaction commits."""


def store_limited(database: Database, packets: int, copies: int) -> None:
    """Store alike copies of each packet under pressure, and finalize their summaries."""
    repository = seed(database)
    press(database, 920)
    for number in range(packets):
        for index in range(copies):
            heard = copy(NOW + timedelta(minutes=number, seconds=index), 0x11111111)
            item = delivery(f"copy-{number}-{index}", replace(heard, packet_id=100 + number))
            apply(database, repository, item)
    finish(database, SETTLED)


def reduce_once(database: Database) -> None:
    """Remove one row, which leaves the hour's note as it was because more rows can follow."""
    assert run(database, DUPLICATES, SETTLED, limit=1) == 1
    assert TEMPORARY_DUPLICATES_NOTE in notes(database)
    assert REDUCED_DUPLICATES_NOTE not in notes(database)


def only_packet(harness: Harness) -> str:
    (row,) = harness.read(TRAFFIC, **PERIOD)["items"]
    return row["id"]


def test_every_later_reception_page_reports_a_partial_batch(harness: Harness) -> None:
    database = harness.database
    store_limited(database, packets=1, copies=6)
    path = f"{TRAFFIC}/{only_packet(harness)}/receptions"

    def read(token: str | None = None) -> dict[str, Any]:
        position = {"page_cursor": token} if token else {}
        return harness.read(path, limit=2, **PERIOD, **position)

    first = read()
    assert (first["total"], first["changed_since_start"]) == (6, False)
    # A cursor without any change in between stays unchanged.
    assert read(first["next_cursor"])["changed_since_start"] is False

    reduce_once(database)
    second = read(first["next_cursor"])
    assert (second["total"], second["changed_since_start"]) == (5, True)
    # Nothing changed after the second page, but the traversal still began before the change.
    third = read(second["next_cursor"])
    assert (third["total"], third["changed_since_start"]) == (5, True)
    assert third["next_cursor"] is None
    pages = (first, second, third)
    assert {page["cursor"] for page in pages} == {first["cursor"]}
    assert [len(page["items"]) for page in pages] == [2, 2, 1]
    markers = {token_field(page["next_cursor"], 6) for page in (first, second)}
    assert len(markers) == 1

    # A new traversal starts from the reduced detail.
    fresh = read()
    assert (fresh["total"], fresh["changed_since_start"]) == (5, False)
    assert read(fresh["next_cursor"])["changed_since_start"] is False


def test_traffic_pages_report_counts_that_a_batch_changed(harness: Harness) -> None:
    store_limited(harness.database, packets=3, copies=4)
    query = {**PERIOD, "limit": 1}
    pages = [harness.read(TRAFFIC, **query)]
    reduce_once(harness.database)
    while (token := pages[-1]["next_cursor"]) is not None:
        pages.append(harness.read(TRAFFIC, **query, page_cursor=token))
    # The batch reduced the oldest packet, which is last in this list.
    counts = [row["reception_count"] for page in pages for row in page["items"]]
    assert counts == [4, 4, 3]
    assert [page["total"] for page in pages] == [3, 3, 3]
    assert [page["changed_since_start"] for page in pages] == [False, True, True]
    assert len({page["cursor"] for page in pages}) == 1


def test_export_headers_report_a_partial_batch(harness: Harness) -> None:
    store_limited(harness.database, packets=1, copies=6)
    query = {**PERIOD, "packet": only_packet(harness), "limit": 2}
    responses = [harness.get("/exports/receptions", **query)]
    reduce_once(harness.database)
    while (token := responses[-1].headers.get("x-next-cursor")) is not None:
        responses.append(harness.get("/exports/receptions", **query, page_cursor=token))
    assert [response.status_code for response in responses] == [200, 200, 200]
    changed = [response.headers["x-changed-since-start"] for response in responses]
    assert changed == ["false", "true", "true"]
    assert len({response.headers["x-data-cursor"] for response in responses}) == 1


def test_an_interrupted_batch_is_not_reported_as_a_change(harness: Harness) -> None:
    database = harness.database
    store_limited(database, packets=1, copies=6)
    path = f"{TRAFFIC}/{only_packet(harness)}/receptions"
    token = harness.read(path, limit=2, **PERIOD)["next_cursor"]

    def unchanged() -> bool:
        page = harness.read(path, limit=2, **PERIOD, page_cursor=token)
        return (page["total"], page["changed_since_start"]) == (6, False)

    with pytest.raises(Interrupted), database.session() as session:
        assert prune(session, DUPLICATES, SETTLED, release_request, limit=1).removed == 1
        # A page reads the rows and their revision from one snapshot, before this commits.
        assert unchanged()
        raise Interrupted
    assert unchanged()


def test_a_cursor_from_before_revisions_continues_but_never_claims_no_change(
    replay: Harness,
) -> None:
    path = "/workspace/nodes"
    first = replay.read(path, limit=1)
    token = first["next_cursor"]
    expected = replay.read(path, limit=1, page_cursor=token)
    assert expected["changed_since_start"] is False

    second = replay.read(path, limit=1, page_cursor=without_marker(token))
    # The position and the range still apply.
    assert (second["items"], second["range"]) == (expected["items"], first["range"])
    assert second["changed_since_start"] is True
    third = replay.read(path, limit=1, page_cursor=second["next_cursor"])
    assert third["changed_since_start"] is True
    assert token_field(second["next_cursor"], 6) != token_field(token, 6)

    # An old cursor still belongs to one query, and an altered marker is refused.
    foreign = replay.get(path, limit=1, page_cursor=without_marker(token), search="f")
    expect_problem(foreign, 422, "invalid_page_cursor")
    altered = replay.get(path, limit=1, page_cursor=forge(token, 6, "unknown"))
    expect_problem(altered, 422, "invalid_page_cursor")


def test_catalog_pages_do_not_depend_on_detail(replay: Harness) -> None:
    sources = replay.read("/workspace/sources", limit=1)["next_cursor"]
    nodes = replay.read("/workspace/nodes", limit=1)["next_cursor"]
    assert (token_field(sources, 0), token_field(nodes, 0)) == (1, 2)
    with replay.database.session() as session:
        bump_detail_revision(session)
    following = replay.read("/workspace/sources", limit=1, page_cursor=sources)
    assert following["changed_since_start"] is False
    following = replay.read("/workspace/nodes", limit=1, page_cursor=nodes)
    assert following["changed_since_start"] is True
