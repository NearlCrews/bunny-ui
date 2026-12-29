"""History routes separate observation, administration, and the export of metadata."""

from uuid import uuid4

import pytest

from backend.tests.history_api.support import ORIGIN, Harness, audits, expect_problem

pytestmark = pytest.mark.integration
PERIOD = "since=2026-08-03T00:00:00Z&until=2026-08-04T00:00:00Z"
OBSERVE = (
    "/storage/status",
    f"/statistics/packets?{PERIOD}",
    "/workspace/nodes",
    "/workspace/links",
    "/workspace/traffic",
    "/workspace/traffic/fixture-packet-1/receptions",
    "/workspace/sources",
    "/workspace/networks",
)
EXPORTS = (
    "/exports/nodes",
    "/exports/traffic",
    "/exports/links",
    "/exports/receptions?packet=fixture-packet-1",
    f"/exports/summary?{PERIOD}",
)
POLICY = {"revision": 1, "limit_bytes": 10**12, "minimum_free_bytes": 10**9}


def test_each_scope_reaches_only_its_own_history_routes(replay: Harness) -> None:
    observer, administrator = replay.credential("observe:read"), replay.credential("admin")
    both = replay.credential("admin", "observe:read")
    for path in OBSERVE:
        assert replay.get(path, observer).status_code == 200, path
        expect_problem(replay.get(path, administrator), 403, "permission_denied")
    assert replay.get("/storage/policy", administrator).status_code == 200
    expect_problem(replay.get("/storage/policy", observer), 403, "permission_denied")
    for path in EXPORTS:
        # An export needs the right to administer and the right to see what it contains.
        for headers in (observer, administrator):
            expect_problem(replay.get(path, headers), 403, "permission_denied")
    assert audits(replay.database, "data.export") == []
    for path in EXPORTS:
        assert replay.get(path, both).status_code == 200, path
    entries = audits(replay.database, "data.export")
    assert [target for _, target, _ in entries] == [
        "nodes",
        "traffic",
        "links",
        "receptions",
        "summary",
    ]
    assert {result for *_, result in entries} == {"completed"}
    assert len({actor for actor, *_ in entries}) == 1
    assert entries[0][0].startswith("credential:")


def test_no_history_route_answers_without_a_session_or_credential(harness: Harness) -> None:
    harness.client.cookies.clear()
    for path in (*OBSERVE, *EXPORTS, "/storage/policy"):
        expect_problem(harness.get(path), 401, "authentication_required")
    denied = harness.client.patch(
        "/api/v1/storage/policy",
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())},
        json=POLICY,
    )
    expect_problem(denied, 401, "authentication_required")


def test_a_policy_change_needs_this_origin_an_administrator_and_a_request_key(
    harness: Harness,
) -> None:
    path, key = "/api/v1/storage/policy", str(uuid4())
    for origin in (None, "https://foreign.invalid", "null"):
        headers = {"Idempotency-Key": key} | ({"Origin": origin} if origin else {})
        response = harness.client.patch(path, headers=headers, json=POLICY)
        expect_problem(response, 403, "origin_denied")
    observer = {**harness.credential("observe:read"), "Idempotency-Key": key}
    expect_problem(
        harness.client.patch(path, headers=observer, json=POLICY), 403, "permission_denied"
    )
    for value in (None, "", "not-a-uuid", key.replace("-", "")):
        headers = {"Origin": ORIGIN} | ({"Idempotency-Key": value} if value is not None else {})
        response = harness.client.patch(path, headers=headers, json=POLICY)
        expect_problem(response, 422, "invalid_idempotency_key")
    assert harness.read("/storage/policy")["revision"] == 1
    assert audits(harness.database, "storage.policy.update") == []
    # A bearer credential is not sent by a browser on its own, so it needs no origin.
    administrator = {**harness.credential("admin"), "Idempotency-Key": key}
    saved = harness.client.patch(path, headers=administrator, json=POLICY)
    assert saved.status_code == 200 and saved.json()["revision"] == 2


def test_documented_parameters_match_what_each_route_accepts(harness: Harness) -> None:
    paths = harness.app.openapi()["paths"]

    def documented(path: str) -> set[str]:
        operation = paths["/api/v1" + path]["get"]
        return {item["name"] for item in operation["parameters"] if item["in"] == "query"}

    assert documented("/workspace/sources") == {"limit", "page_cursor"}
    assert documented("/workspace/networks") == {"limit", "page_cursor"}
    assert documented("/exports/{kind}") >= {"format", "family", "packet", "page_cursor", "source"}
    for path in ("/workspace/{kind}", "/statistics/{family}"):
        names = documented(path)
        assert "page_cursor" in names and not names & {"format", "family", "packet"}
