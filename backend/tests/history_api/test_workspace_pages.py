"""Detail pages reach every record that the workspace counts, exactly once and in order."""

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

import pytest
from bunnyui.domain.workspace import EVIDENCE_TYPES, LINK_LIMIT, NODE_LIMIT, TRAFFIC_LIMIT
from bunnyui.storage import workspace_pages
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import NetworkRow
from sqlalchemy import update

from backend.tests.history_api.support import (
    Harness,
    advance_cursor,
    audits,
    expect_problem,
    forge,
    node_row,
    pack,
    restore_epoch,
    source_row,
    token_field,
    traverse,
    utc,
)
from backend.tests.retention.support import (
    DAY,
    NETWORK,
    NEXT_DAY,
    OTHER_NETWORK,
    at,
    compute,
    link,
    packet,
    reception,
    store,
)

pytestmark = pytest.mark.integration
PERIOD = {"since": utc(DAY), "until": utc(NEXT_DAY)}
RIDGE_PACKET = "/workspace/traffic/fixture-packet-1/receptions"


@dataclass(frozen=True)
class Expected:
    """IDs in the documented order, computed here instead of by PostgreSQL."""

    nodes: list[str]
    traffic: list[str]
    receptions: list[str]


def store_beyond_previews(harness: Harness) -> Expected:
    nodes = [f"node-{index:05d}" for index in range(NODE_LIMIT + 1)]
    store(harness.database, source_row())
    store(harness.database, *(node_row(id) for id in nodes))
    size = len(nodes)
    store(
        harness.database,
        *(
            link(
                f"link-{index}",
                at(9),
                transmitter=nodes[index % size],
                # The second round pairs each node with another one, so that no pair repeats.
                receiver=nodes[(index + 1 + index // size) % size],
                reporter=nodes[(index + 1 + index // size) % size],
                evidence="local_reception",
            )
            for index in range(LINK_LIMIT + 1)
        ),
    )
    # Few distinct times and mixed case leave most of the order to the ID tie break.
    packets = {
        f"{'Pp'[index % 2]}-{index:03d}": at(10) + timedelta(minutes=index % 3)
        for index in range(TRAFFIC_LIMIT + 5)
    }
    rows: list[object] = [packet(id) for id in packets]
    rows += [reception(f"rx-{id}", id, time) for id, time in packets.items()]
    copies = {
        f"{'éAa'[index % 3]}-{index}": (index % 2 == 0, at(8) + timedelta(minutes=index % 4))
        for index in range(45)
    }
    rows.append(packet("busy"))
    rows += [
        reception(id, "busy", time, counts_as_traffic=counted)
        for id, (counted, time) in copies.items()
    ]
    store(harness.database, *rows)
    # The latest counted copy dates a packet.
    packets["busy"] = max(time for counted, time in copies.values() if counted)
    return Expected(
        nodes,
        sorted(packets, key=lambda id: (packets[id], id), reverse=True),
        sorted(copies, key=lambda id: (*copies[id], id), reverse=True),
    )


def test_pages_reach_every_record_that_the_previews_leave_out(harness: Harness) -> None:
    expected = store_beyond_previews(harness)
    workspace = harness.read("/workspace", **PERIOD)
    bounds = workspace["bounds"]
    assert bounds["nodes_truncated"] and bounds["links_truncated"] and bounds["traffic_truncated"]

    nodes = traverse(harness, "/workspace/nodes", 500, **PERIOD).items
    assert [row["id"] for row in nodes] == expected.nodes
    assert len(nodes) == workspace["statistics"]["nodes"]

    links = traverse(harness, "/workspace/links", 500, **PERIOD).items
    assert len({row["id"] for row in links}) == len(links) == LINK_LIMIT + 1
    assert len(links) == bounds["total_links"]
    keys = [(row["transmitter"], row["receiver"]) for row in links]
    assert keys == sorted(keys)

    traffic = traverse(harness, "/workspace/traffic", 41, **PERIOD).items
    assert [row["id"] for row in traffic] == expected.traffic
    assert len(traffic) == bounds["total_traffic"]
    assert traffic[:TRAFFIC_LIMIT] == workspace["traffic"]

    busy = next(row for row in traffic if row["id"] == "busy")
    copies = traverse(harness, "/workspace/traffic/busy/receptions", 7, **PERIOD).items
    assert [row["id"] for row in copies] == expected.receptions
    assert busy["receptions_truncated"] and busy["receptions"] == copies[:20]
    assert (busy["observation_count"], busy["reception_count"]) == (45, 23)
    assert sum(row["counts_as_traffic"] for row in copies) == 23


SELECTORS: tuple[dict[str, str], ...] = (
    {},
    {"protocol": "meshcore"},
    {"network": "fixture-meshtastic"},
    {"source": "fixture-mqtt"},
    {"source": "fixture-mqtt", "connection": "serial"},
    {"connection": "mqtt"},
    {"connection": "serial"},
    *({"evidence": value} for value in EVIDENCE_TYPES),
    {"search": "fixture RIDGE"},
    {"search": "nothing has this name"},
    {"watched": "false"},
    {"watched": "true"},
    {"node": "fixture-ridge"},
)


def test_pages_and_the_workspace_agree_for_every_selector(replay: Harness) -> None:
    for selector in SELECTORS:
        workspace = replay.read("/workspace", **selector)
        matching = [row for row in workspace["nodes"] if not row["context_only"]]
        assert traverse(replay, "/workspace/nodes", 2, **selector).items == matching, selector
        assert workspace["statistics"]["nodes"] == len(matching)
        # One link for each page also checks that a page boundary cannot change a cached repeat.
        links = traverse(replay, "/workspace/links", 1, **selector).items
        assert links == workspace["links"], selector
        traffic = traverse(replay, "/workspace/traffic", 2, **selector).items
        assert traffic == workspace["traffic"], selector
        assert len(traffic) == workspace["bounds"]["total_traffic"]
        if selector in ({}, {"connection": "mqtt"}, {"node": "fixture-ridge"}):
            for row in traffic:
                path = f"/workspace/traffic/{row['id']}/receptions"
                assert replay.read(path, **selector)["items"] == row["receptions"], selector


def test_an_empty_selection_differs_from_an_unknown_packet(replay: Harness) -> None:
    empty = replay.read(RIDGE_PACKET, source="fixture-meshcore-companion")
    assert (empty["items"], empty["total"], empty["next_cursor"]) == ([], 0, None)
    assert empty["range"] is not None
    for id in ("absent", "x" * 121, "null%00byte"):
        path = f"/workspace/traffic/{id}/receptions"
        expect_problem(replay.get(path), 404, "not_found")
    expect_problem(replay.get("/workspace/receptions"), 404, "not_found")
    with replay.database.session() as session:
        session.execute(update(RuntimeState).values(fixture_mode=False))
    # A live workspace has no authored packet, so its ID is unknown there.
    expect_problem(replay.get(RIDGE_PACKET), 404, "not_found")


def test_a_cursor_belongs_to_one_list_query_and_restore(replay: Harness) -> None:
    first = replay.read("/workspace/nodes", limit=1)
    token = first["next_cursor"]
    copies = replay.read(RIDGE_PACKET, limit=1)["next_cursor"]
    sources = replay.read("/workspace/sources", limit=1)["next_cursor"]
    for path, cursor, params in (
        ("/workspace/links", token, {}),
        ("/workspace/sources", token, {}),
        ("/workspace/networks", sources, {}),
        # A catalog cursor has no time range, which the default range must not assume.
        ("/workspace/nodes", sources, {}),
        ("/workspace/nodes", token, {"protocol": "meshtastic"}),
        ("/workspace/nodes", token, {"search": "f"}),
        ("/workspace/nodes", token, PERIOD),
        ("/workspace/traffic/fixture-packet-2/receptions", copies, {}),
    ):
        response = replay.get(path, page_cursor=cursor, **params)
        expect_problem(response, 422, "invalid_page_cursor")

    # The page size is not part of the query, so a client can change it.
    rest = replay.read("/workspace/nodes", limit=500, page_cursor=token)
    assert first["total"] == 1 + len(rest["items"]) and rest["changed_since_start"] is False
    advance_cursor(replay.database)
    later = replay.read("/workspace/nodes", limit=1, page_cursor=token)
    assert later["changed_since_start"] is True and later["cursor"] != first["cursor"]
    # Every later page still reports the change since the first page.
    final = replay.read("/workspace/nodes", limit=1, page_cursor=later["next_cursor"])
    assert final["changed_since_start"] is True
    restore_epoch(replay.database)
    for path, cursor in (("/workspace/nodes", token), ("/workspace/sources", sources)):
        expect_problem(replay.get(path, page_cursor=cursor), 409, "page_epoch_changed")


def test_a_long_summary_cursor_is_refused_by_detail_lists_and_exports(harness: Harness) -> None:
    store(
        harness.database,
        packet("p"),
        reception("first", "p", at(9)),
        reception("second", "p", at(10)),
    )
    compute(harness.database, NEXT_DAY + timedelta(hours=12))
    # A summary can cover more days than any detail query accepts.
    summary = {"since": utc(DAY), "until": utc(DAY + timedelta(days=32)), "grain": "hourly"}
    path = "/statistics/receptions"
    token = harness.read(path, **summary, limit=1)["next_cursor"]
    assert token_field(token, 1) == "rollups"
    assert len(harness.read(path, **summary, limit=1, page_cursor=token)["items"]) == 1

    for route, params in (
        ("/workspace/nodes", {}),
        ("/workspace/links", {}),
        ("/workspace/traffic", {}),
        ("/workspace/traffic/p/receptions", {}),
        ("/exports/nodes", {}),
        ("/exports/links", {}),
        ("/exports/traffic", {}),
        ("/exports/receptions", {"packet": "p"}),
    ):
        for period in ({}, PERIOD):
            response = harness.get(route, page_cursor=token, **params, **period)
            expect_problem(response, 422, "invalid_page_cursor")
    assert audits(harness.database, "data.export") == []


def test_a_continued_default_range_does_not_move_with_the_clock(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = [at(30)]

    def now() -> datetime:
        return clock[0]

    monkeypatch.setattr(workspace_pages, "utc_now", now)

    def heard(id: str, hour: float) -> None:
        store(harness.database, packet(id), reception(f"rx-{id}", id, at(hour)))

    for id, hour in (("oldest", 6.5), ("middle", 20), ("newest", 29)):
        heard(id, hour)
    path = "/workspace/traffic"
    pages = [harness.read(path, limit=1)]
    clock[0] = at(31)
    # This packet is newer than the frozen range. The oldest one left a moving range.
    heard("after", 30.5)
    while (token := pages[-1]["next_cursor"]) is not None:
        pages.append(harness.read(path, limit=1, page_cursor=token))
    assert [row["id"] for page in pages for row in page["items"]] == ["newest", "middle", "oldest"]
    assert {page["total"] for page in pages} == {3}
    assert all(page["range"] == pages[0]["range"] for page in pages)
    fresh = harness.read(path)
    assert [row["id"] for row in fresh["items"]] == ["after", "newest", "middle"]
    # A client can also repeat the range that the first page reported.
    token, period = pages[0]["next_cursor"], pages[0]["range"]
    explicit = harness.read(path, limit=1, page_cursor=token, **period)
    assert explicit["items"] == pages[1]["items"]


def test_altered_cursors_are_refused_without_an_internal_failure(replay: Harness) -> None:
    nodes = replay.read("/workspace/nodes", limit=1)["next_cursor"]
    traffic = replay.read("/workspace/traffic", limit=1)["next_cursor"]
    copies = replay.read(RIDGE_PACKET, limit=1)["next_cursor"]
    epoch = token_field(nodes, 2).rsplit(":", 1)[0]
    since, until = token_field(nodes, 4)
    time, packet_id = token_field(traffic, 5)
    nested = base64.urlsafe_b64encode(b"[" * 1500 + b"]" * 1500).decode()
    altered = {
        "/workspace/nodes": (
            "",
            "*",
            "é",
            nodes[:-3],
            nested,
            pack({"kind": "nodes"}),
            forge(nodes, 0, 1),
            forge(nodes, 1, "unknown"),
            forge(nodes, 1, ["nodes"]),
            forge(nodes, 2, f"{epoch}:999999"),
            forge(nodes, 2, f"{epoch}:-1"),
            forge(nodes, 3, "0" * 64),
            forge(nodes, 4, None),
            forge(nodes, 4, [until, since]),
            forge(nodes, 4, [since[:19], until[:19]]),
            forge(nodes, 4, ["2026-01-01T00:00:00+00:00", until]),
            forge(nodes, 5, []),
            forge(nodes, 5, ["a", "b"]),
            forge(nodes, 5, ["null\x00byte"]),
            forge(nodes, 5, ["lone\ud800surrogate"]),
            forge(nodes, 5, [7]),
        ),
        "/workspace/traffic": (
            forge(traffic, 5, ["yesterday", packet_id]),
            forge(traffic, 5, [time[:19], packet_id]),
            forge(traffic, 5, [time]),
        ),
        RIDGE_PACKET: (forge(copies, 5, ["2", *token_field(copies, 5)[1:]]),),
    }
    for path, tokens in altered.items():
        for index, token in enumerate(tokens):
            response = replay.get(path, page_cursor=token)
            assert response.status_code == 422, (path, index, response.text)
            assert response.json()["code"] == "invalid_page_cursor"


@pytest.mark.parametrize(
    "path,params,code",
    [
        # A parameter of another route is refused, because ignoring it would mislead.
        ("nodes", {"format": "csv"}, "invalid_request"),
        ("nodes", {"packet": "fixture-packet-1"}, "invalid_request"),
        ("nodes", {"limit": ["1", "2"]}, "invalid_request"),
        ("sources", {"protocol": "meshcore"}, "invalid_request"),
        ("nodes", {"limit": "0"}, "invalid_request"),
        ("nodes", {"limit": "501"}, "invalid_request"),
        ("nodes", {"limit": "1_0"}, "invalid_request"),
        ("nodes", {"limit": "\u0663"}, "invalid_request"),
        ("nodes", {"limit": "9" * 5000}, "invalid_request"),
        ("nodes", {"watched": "yes"}, "invalid_request"),
        ("nodes", {"since": utc(DAY)}, "invalid_time_range"),
        ("nodes", {"since": utc(NEXT_DAY), "until": utc(DAY)}, "invalid_time_range"),
        ("nodes", {"since": utc(DAY), "until": utc(at(24 * 31 + 1))}, "invalid_time_range"),
        ("nodes", {"since": "2026-08-03T00:00:00", "until": utc(NEXT_DAY)}, "invalid_time_range"),
        # This local time has no UTC equivalent.
        ("nodes", {"since": "0001-01-01T00:00:00+05:00", "until": utc(DAY)}, "invalid_time_range"),
        ("nodes", {"evidence": "bogus"}, "invalid_workspace_filter"),
        ("nodes", {"node": "absent"}, "invalid_workspace_filter"),
        ("nodes", {"node": "null\x00byte"}, "invalid_workspace_filter"),
        ("traffic", {"search": "x" * 121}, "invalid_workspace_filter"),
    ],
)
def test_unsupported_selectors_have_a_specific_problem(
    harness: Harness, path: str, params: dict[str, Any], code: str
) -> None:
    expect_problem(harness.get(f"/workspace/{path}", **params), 422, code)


def test_catalog_pages_list_every_selector_that_the_options_cut(harness: Harness) -> None:
    # Mixed case separates code point order from a database locale's order.
    ids = [f"{'Zz'[index % 2]}-{index:03d}" for index in range(501)]
    store(
        harness.database,
        source_row(),
        *(source_row(id) for id in ids),
        *(NetworkRow(id=id, name=id, protocol="meshtastic") for id in (*ids, NETWORK)),
    )
    # One network is configured and observed. Another one is known only from a node.
    store(harness.database, node_row("one"), node_row("two", network_id=OTHER_NETWORK))
    options = harness.read("/workspace", **PERIOD)["options"]
    assert options["sources_truncated"] and options["networks_truncated"]
    assert len(options["sources"]) == len(options["networks"]) == 200

    sources = traverse(harness, "/workspace/sources", 250)
    assert [row["id"] for row in sources.items] == sorted([*ids, "fictional-source"])
    assert len(sources.pages) == 3
    networks = traverse(harness, "/workspace/networks", 250)
    assert networks.items == sorted([*ids, NETWORK, OTHER_NETWORK])
    for selector in ({"source": "z-499"}, {"network": "z-499"}):
        assert harness.read("/workspace/nodes", **PERIOD, **selector)["total"] == 0


def test_retired_detail_interval_is_not_reported_as_an_empty_complete_result(
    harness: Harness,
) -> None:
    from bunnyui.storage.retention_tables import MaintenanceStateRow

    from backend.tests.retention.support import DAY, NEXT_DAY

    with harness.database.session() as session:
        state = session.get(MaintenanceStateRow, 1)
        assert state is not None
        state.detail_floor = NEXT_DAY
    params = {"since": utc(DAY), "until": utc(NEXT_DAY)}
    for path in ("/workspace", "/workspace/nodes", "/workspace/traffic", "/workspace/links"):
        expect_problem(harness.get(path, **params), 409, "detail_history_expired")
