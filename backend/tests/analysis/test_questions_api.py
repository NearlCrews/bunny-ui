"""The routes for questions and for the provider, as a browser and as other callers use them."""

from datetime import timedelta
from itertools import combinations
from threading import Event
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.analysis import LIMITATION_TEXT, METHOD_LIMITS, Limitation
from bunnyui.domain.analysis_runs import RunState
from bunnyui.domain.auth import ALL_PERMISSIONS
from bunnyui.domain.observations import utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.model_requests import LOST_AFTER
from bunnyui.storage.models import NodeProjection
from sqlalchemy import text

from backend.tests.analysis.desk import KEY, Desk, answered, called, open_desk, snapshot
from backend.tests.analysis.test_mesh_facts import at
from backend.tests.history_api.support import ORIGIN, expect_problem, install_fixture
from backend.tests.retention.support import NODE, RECEIVER

pytestmark = pytest.mark.integration
WINDOW = {"since": at(0).isoformat(), "until": at(24).isoformat()}
READ = {"observe:read", "analysis:use"}


def call(
    desk: Desk,
    method: str,
    path: str,
    body: object = None,
    headers: dict[str, str] | None = None,
    **params: Any,
) -> Any:
    return desk.harness.client.request(
        method,
        "/api/v1/analysis" + path,
        json=body,
        params=params or None,
        headers={"Origin": ORIGIN, "Idempotency-Key": str(uuid4())} if headers is None else headers,
    )


def ok(response: Any, status: int = 200) -> Any:
    assert response.status_code == status, response.text
    return response.json() if response.content else None


def ask(desk: Desk, text: str = "Is Ridge healthy?", **changes: Any) -> Any:
    body = {"question": text, "window": WINDOW, **changes}
    return ok(call(desk, "POST", "/preview", body), 201)


def test_a_person_previews_starts_reads_and_deletes_a_question(desk: Desk) -> None:
    asked = "Is Ridge healthy, and which alert would help?"
    preview = ask(desk, asked, transmitter=NODE, receiver=RECEIVER)
    assert preview["asked"] == asked.replace("Ridge", "Node-1")
    assert preview["question"] == asked
    assert (preview["provider"], preview["blocked"]) == ("OpenRouter", None)
    assert {(item["alias"], item["name"]) for item in preview["aliases"]} >= {
        ("Node-1", "Ridge"),
        ("Node-2", "Valley"),
    }
    assert "Ridge" not in preview["payload"]["text"]
    assert preview["payload"]["bytes"] == len(preview["payload"]["text"].encode())
    assert ok(call(desk, "GET", "/threads")) == []

    desk.provider.replies = [
        called(snapshot()),
        answered(
            summary="Node-1 and other nodes: [[E1]] were heard.",
            findings=[
                {
                    "kind": "observed",
                    "text": "The sources heard [[E1]] nodes.",
                    "evidence": ["E1"],
                    "limits": "",
                    "would_help": "",
                }
            ],
            next_steps=["Look at Node-1."],
            rule_template="silent-node",
            rule_node="Node-1",
        ),
    ]
    started = ok(call(desk, "POST", "/runs", {"preview_id": preview["run_id"]}), 202)
    assert (started["state"], started["evidence"]) == ("queued", [])
    ended = desk.finish(desk.run(started["id"]))
    assert ended.state is RunState.COMPLETED, ended.problems

    shown = ok(call(desk, "GET", f"/runs/{started['id']}"))
    words = "".join(part["text"] for part in shown["answer"]["summary"])
    # A person reads the present name, and each value comes from the stored fact.
    assert words.startswith("Ridge and other nodes: 1 were")
    assert shown["answer"]["rule_template"] == "silent-node"
    assert shown["answer"]["rule_node_id"] == NODE
    fact = next(item for item in shown["evidence"] if item["name"] == "E1")["fact"]
    assert fact["metric"] == "nodes_heard" and fact["value"] == 1
    # What this data lacks comes before what holds for every calculation.
    method = [LIMITATION_TEXT[item] for item in Limitation if item in METHOD_LIMITS]
    kinds = [note in method for note in shown["limitations"]]
    assert kinds == sorted(kinds) and set(kinds) == {False, True}
    assert shown["cost"] == 2_000
    assert "reply" not in shown["turns"][0]
    sent = ok(call(desk, "GET", f"/runs/{started['id']}/payloads"))
    assert [item["text"] for item in sent] == desk.provider.seen
    assert sent[0]["text"] == preview["payload"]["text"]

    [listed] = ok(call(desk, "GET", "/threads"))
    assert (listed["question"], listed["state"]) == (asked, "completed")
    thread = ok(call(desk, "GET", f"/threads/{listed['id']}"))
    assert [run["id"] for run in thread["runs"]] == [started["id"]]
    with desk.database.session() as session:
        session.get_one(NodeProjection, NODE).name = "New ridge"
    shown = ok(call(desk, "GET", f"/runs/{started['id']}"))
    assert shown["answer"]["summary"][0]["text"].startswith("New ridge")
    ok(call(desk, "DELETE", f"/threads/{listed['id']}"), 204)
    expect_problem(call(desk, "GET", f"/runs/{started['id']}"), 404, "analysis_run_not_found")


def test_a_period_counts_back_from_the_clock_of_the_records(database: Database) -> None:
    install_fixture(database)
    with open_desk(database) as desk:
        now = ok(call(desk, "GET", "/availability"))["now"]
        assert now == ok(call(desk, "GET", "/snapshot"))["window"]["until"]
        assert now == desk.harness.read("/workspace")["range"]["until"]


def test_a_window_is_sent_in_utc_whatever_offset_it_has(desk: Desk) -> None:
    """The offsets of the two ends differ, because the clocks change between them."""
    windows = (
        {"since": "2026-10-31T20:00:00-04:00", "until": "2026-11-02T00:00:00-05:00"},
        {"since": "2026-11-01T00:00:00Z", "until": "2026-11-02T05:00:00Z"},
    )
    local, utc = (ask(desk, window=window)["payload"]["text"] for window in windows)
    assert local == utc
    assert "2026-11-01T00:00Z" in utc and "2026-11-02T05:00Z" in utc
    assert "-04:00" not in local and "-05:00" not in local
    edge = {"since": "0001-01-01T00:00:00+14:00", "until": "2026-11-02T05:00:00Z"}
    expect_problem(
        call(desk, "POST", "/preview", {"question": "Hm?", "window": edge}),
        422,
        "invalid_time_range",
    )


def test_each_stored_request_says_whether_it_left(desk: Desk) -> None:
    def payloads(id: str) -> list[tuple[str, str | None, bool]]:
        listed = ok(call(desk, "GET", f"/runs/{id}/payloads"))
        return [(item["state"], item["code"], item["sent_at"] is not None) for item in listed]

    waiting = ask(desk)["run_id"]
    assert payloads(waiting) == [("ready", None, False)]
    ok(call(desk, "POST", "/runs", {"preview_id": waiting}), 202)
    assert payloads(waiting) == [("ready", None, False)]
    ok(call(desk, "POST", f"/runs/{waiting}/cancel"))
    assert payloads(waiting) == [("failed", "canceled", False)]

    desk.provider.replies = [called(snapshot())]
    run = desk.start()
    assert desk.sender.send_once(Event()) and desk.questions.work()
    assert payloads(run.id) == [("answered", None, True), ("ready", None, False)]
    assert desk.requests.next_request() is not None
    assert payloads(run.id)[1] == ("sent", None, True)
    desk.clock.forward(seconds=LOST_AFTER.total_seconds() + 1)
    desk.requests.recover()
    assert payloads(run.id)[1] == ("failed", "model_outcome_unknown", True)


def test_a_run_shows_how_long_it_works(desk: Desk) -> None:
    preview = ask(desk)["run_id"]
    ok(call(desk, "POST", "/runs", {"preview_id": preview}), 202)
    desk.clock.forward(seconds=30)
    assert ok(call(desk, "GET", f"/runs/{preview}"))["elapsed"] == 30
    desk.finish(desk.run(preview))
    # The start and the end say it for a run that ended.
    assert ok(call(desk, "GET", f"/runs/{preview}"))["elapsed"] is None


@pytest.mark.parametrize("caller", ["other", "revoked", "without analysis:use"])
def test_no_route_shows_a_question_to_another_caller(
    desk: Desk, capsys: pytest.CaptureFixture[str], caller: str
) -> None:
    question = "Is Ridge healthy at the zebrawood dam?"
    desk.provider.replies = [called(snapshot()), answered()]
    run = desk.finish(desk.start(question))
    assert run.state is RunState.COMPLETED
    secrets = (run.id, run.thread_id, "zebrawood", "The sources heard")
    ids = {"run_id": run.id, "thread_id": run.thread_id}
    bodies = {
        ("post", "/preview"): {"question": "Hm?", "window": WINDOW, "thread_id": run.thread_id},
        ("post", "/runs"): {"preview_id": run.id},
        ("put", "/provider"): {
            "revision": 0,
            "enabled": False,
            "model": "openai/gpt-6.2-sol",
            "run_limit": 500_000,
            "day_limit": 1_000_000,
            "month_limit": 2_000_000,
        },
        ("put", "/provider/key"): {"revision": 0, "key": KEY},
    }
    held = ALL_PERMISSIONS - ({"analysis:use"} if caller.startswith("without") else set())
    headers = desk.harness.credential(*sorted(held))
    if caller == "revoked":
        principal = desk.auth.authenticate(headers["Authorization"], None)
        desk.auth.revoke_credential(desk.owner, principal.id)
    prefix = "/api/v1/analysis"
    routes = [
        (method, path.removeprefix(prefix))
        for path, item in desk.harness.client.get("/api/v1/openapi.json").json()["paths"].items()
        if path.startswith(prefix)
        for method in item
    ]
    assert len(routes) >= 18 and set(bodies) <= set(routes)
    window: dict[str, Any] = {**WINDOW}
    shown: set[str] = set()
    for method, path in routes:
        parameters = {**window, "revision": "0"} if method == "delete" else window
        response = call(
            desk,
            method,
            path.format(**ids),
            bodies.get((method, path)),
            {**headers, "Idempotency-Key": str(uuid4())},
            **parameters,
        )
        assert not any(secret in response.text for secret in secrets), (method, path)
        if caller == "revoked":
            expect_problem(response, 401, "authentication_required")
        elif "{" in path or (method, path) == ("post", "/runs"):
            assert response.status_code == (403 if caller.startswith("without") else 404)
        if method == "get":
            shown.update(
                secret
                for secret in secrets
                if secret in call(desk, method, path.format(**ids), **window).text
            )
    # The owner sees each of them, so the search above can find them.
    assert shown == set(secrets)
    assert desk.run(run.id) == run

    wrong = call(desk, "POST", "/preview", {"question": question, "window": WINDOW, "more": 1})
    expect_problem(wrong, 422, "invalid_request")
    assert "zebrawood" not in wrong.text
    with desk.database.session() as session:
        # The event stream reads only this table.
        events = session.scalars(text("SELECT to_jsonb(e)::text FROM ui_event e")).all()
        audit = session.scalars(text("SELECT to_jsonb(a)::text FROM auth_audit a")).all()
    assert not any(secret in row for row in events for secret in secrets)
    assert not any("zebrawood" in row or "The sources heard" in row for row in audit)
    written = capsys.readouterr()
    assert not any(secret in written.out + written.err for secret in secrets)


def test_every_permission_set_gets_only_what_it_allows(desk: Desk) -> None:
    run = desk.finish(desk.start())
    routes = (
        ("GET", "/availability", None, READ),
        ("POST", "/preview", {"question": "Fictional?", "window": WINDOW}, READ),
        ("POST", "/runs", {"preview_id": run.id}, READ | {"analysis:cloud"}),
        ("GET", f"/runs/{run.id}", None, READ),
        ("GET", f"/runs/{run.id}/payloads", None, READ),
        ("POST", f"/runs/{run.id}/cancel", None, READ),
        ("GET", "/threads", None, READ),
        ("GET", f"/threads/{run.thread_id}", None, READ),
        ("DELETE", f"/threads/{run.thread_id}", None, READ),
        ("GET", "/provider", None, {"admin"}),
    )
    scopes = ("observe:read", "analysis:use", "analysis:cloud", "admin")
    for size in range(1, len(scopes) + 1):
        for held in combinations(scopes, size):
            headers = desk.harness.credential(*held)
            for method, path, body, needed in routes:
                response = call(desk, method, path, body, headers)
                if needed <= set(held):
                    # The question belongs to the owner. For this caller it does not exist.
                    foreign = run.id in path or run.thread_id in path or path == "/runs"
                    assert response.status_code == (404 if foreign else response.status_code)
                    assert response.status_code != 403, (held, path)
                else:
                    expect_problem(response, 403, "permission_denied")
                assert run.question not in response.text or path == "/preview"
    assert desk.run(run.id) == run


def test_a_caller_without_the_cloud_permission_can_still_preview(desk: Desk) -> None:
    headers = desk.harness.credential(*READ)
    body = {"question": "Fictional?", "window": WINDOW}
    preview = ok(call(desk, "POST", "/preview", body, headers), 201)
    assert preview["blocked"] == "permission_denied"
    assert ok(call(desk, "GET", "/availability", headers=headers))["blocked"] == "permission_denied"


def test_the_provider_settings_never_return_the_key(desk: Desk) -> None:
    before = ok(call(desk, "GET", "/provider"))
    assert before["settings"]["key"]["state"] == "usable"
    revision = before["settings"]["revision"]
    stored = call(desk, "PUT", "/provider/key", {"revision": revision, "key": KEY})
    assert ok(stored)["settings"]["key"]["state"] == "unchecked"
    assert KEY not in stored.text and KEY[-6:] not in stored.text
    expect_problem(
        call(desk, "PUT", "/provider/key", {"revision": revision, "key": KEY}),
        409,
        "revision_conflict",
    )
    wrong = call(desk, "PUT", "/provider/key", {"revision": revision + 1, "key": "sk-wrong-key"})
    expect_problem(wrong, 422, "invalid_provider_key")
    assert "sk-wrong-key" not in wrong.text
    settings = {
        "revision": revision + 1,
        "enabled": True,
        "model": "openai/gpt-6.2-sol",
        "run_limit": 500_000,
        "day_limit": 1_000_000,
        "month_limit": 2_000_000,
    }
    saved = ok(call(desk, "PUT", "/provider", settings))["settings"]
    assert (saved["model"], saved["budgets"]["run"]) == ("openai/gpt-6.2-sol", 500_000)
    for change, code in (
        ({"model": "fictional/model"}, "unknown_model"),
        ({"run_limit": 3_000_000}, "invalid_budget"),
        ({"run_limit": 1}, "invalid_budget"),
    ):
        body = {**settings, "revision": revision + 2, **change}
        expect_problem(call(desk, "PUT", "/provider", body), 422, code)
    deleted = ok(call(desk, "DELETE", "/provider/key", revision=revision + 2))["settings"]
    assert (deleted["key"]["state"], deleted["enabled"]) == ("missing", False)
    now = utc_now()
    events = desk.harness.client.get(
        "/api/v1/auth/audit",
        params={
            "since": (now - timedelta(days=1)).isoformat(),
            "until": (now + timedelta(hours=1)).isoformat(),
        },
    ).text
    assert "analysis.key" in events and KEY not in events


def test_a_preview_expires_when_the_model_changes(desk: Desk) -> None:
    preview = ask(desk)
    settings = ok(call(desk, "GET", "/provider"))["settings"]
    body = {
        "revision": settings["revision"],
        "enabled": True,
        "model": "openai/gpt-6.2-sol",
        "run_limit": 1_000_000,
        "day_limit": 5_000_000,
        "month_limit": 25_000_000,
    }
    ok(call(desk, "PUT", "/provider", body))
    expect_problem(
        call(desk, "POST", "/runs", {"preview_id": preview["run_id"]}),
        409,
        "analysis_preview_expired",
    )


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"transmitter": NODE}, "invalid_link"),
        ({"filters": {"node": "missing"}}, "invalid_workspace_filter"),
        ({"thread_id": "missing"}, "analysis_thread_not_found"),
        ({"question": "\u200b"}, "invalid_question"),
        ({"unknown": True}, "invalid_request"),
    ],
)
def test_a_wrong_question_has_a_clear_reason(
    desk: Desk, changes: dict[str, Any], code: str
) -> None:
    response = call(desk, "POST", "/preview", {"question": "Hm?", "window": WINDOW, **changes})
    assert response.status_code in {404, 422}
    assert response.json()["code"] == code, response.text
    assert response.json()["detail"]


def test_the_authored_replay_answers_without_a_key(desk: Desk) -> None:
    from bunnyui.storage.models import RuntimeState

    with desk.database.session() as session:
        session.get_one(RuntimeState, 1).fixture_mode = True
    revision = ok(call(desk, "GET", "/provider"))["settings"]["revision"]
    ok(call(desk, "DELETE", "/provider/key", revision=revision))
    preview = ask(desk, "Alert me when a node is silent")
    assert (preview["provider"], preview["blocked"]) == ("Scripted demonstration", None)
    ok(call(desk, "POST", "/runs", {"preview_id": preview["run_id"]}), 202)
    ended = desk.finish(desk.run(preview["run_id"]))
    assert ended.state is RunState.COMPLETED, (ended.code, ended.problems)
    assert (ended.cost, ended.repairs, desk.provider.seen) == (0, 0, [])
    assert ok(call(desk, "GET", "/availability"))["fixture_mode"] is True
    assert ended.answer is not None and ended.answer.rule_template == "silent-node"
