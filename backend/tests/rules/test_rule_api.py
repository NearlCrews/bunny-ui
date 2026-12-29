"""Rule routes check each permission, name each problem, and never enable a rule by accident."""

import json
from collections.abc import Callable, Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, cast
from uuid import uuid4

import pytest
from bunnyui.domain.auth import ALL_PERMISSIONS, AuthError, Principal
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import RuleError
from bunnyui.domain.rule_views import AutomationSettings, SettingsChange, StoredRule
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.services.rules import RuleService
from bunnyui.storage.rule_tables import RuleRow, RuleRunRow, RuleSignalRow
from bunnyui.storage.rules import PostgresRuleRepository

from backend.tests.api.owner import ORIGIN, OwnerApi, owner_client
from backend.tests.rules.bench import ACTOR, RADIO_A, SENDER_ID, RuleBench
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import message_rule, rule, scheduled

pytestmark = pytest.mark.integration


@dataclass
class Api(OwnerApi):
    bench: RuleBench

    def draft(self, value: dict[str, Any] | None = None) -> dict[str, Any]:
        response = self.call("POST", "/rules", {"definition": value or rule()})
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def api(bench: RuleBench) -> Iterator[Api]:
    service = RuleService(bench.rules, Re2Patterns())
    with owner_client(bench.database, rule_service=service) as client:
        yield Api(client, bench)


def test_the_owner_can_draft_enable_pause_and_delete(api: Api) -> None:
    created = api.draft()
    summary = created["summary"]
    assert (summary["status"], summary["origin"]) == ("disabled", "custom")
    assert created["check"]["issues"] == [] and created["check"]["missing_permissions"] == []
    assert created["check"]["permissions"] == ["messages:read", "messages:send"]
    assert created["check"]["estimate"]["sends"] > 0
    path = f"/rules/{summary['id']}"
    enabled = api.call("POST", f"{path}/enable", {"revision": 1}).json()
    assert enabled["summary"]["status"] == "enabled" and enabled["active"] == created["draft"]
    paused = api.call("POST", f"{path}/pause", {"revision": 2}).json()
    assert paused["summary"]["status"] == "paused"
    assert api.call("POST", f"{path}/resume", {"revision": 3}).status_code == 200
    assert api.call("DELETE", f"{path}?revision=4").status_code == 204
    assert api.call("GET", path).status_code == 404
    assert api.call("GET", "/rules").json() == []


def test_a_definition_survives_the_round_trip(api: Api) -> None:
    for value in (rule(), scheduled(), *_templates(api)):
        created = api.draft(value)
        again = api.call("POST", "/rules", {"definition": created["draft"]})
        assert again.status_code == 201 and again.json()["draft"] == created["draft"]


def _templates(api: Api) -> list[dict[str, Any]]:
    return [item["definition"] for item in api.call("GET", "/rules/catalog").json()["templates"]]


def test_no_request_can_create_an_enabled_or_generated_rule(api: Api) -> None:
    for extra in ({"origin": "generated"}, {"status": "enabled"}, {"enabled": True}):
        response = api.call("POST", "/rules", {"definition": rule(), **extra})
        assert response.status_code == 422, extra
    assert api.bench.count(RuleRow) == 0


@pytest.mark.parametrize(
    "change,code,field",
    [
        ({"unexpected": 1}, "unknown_rule_field", "rule"),
        ({"trigger": {"kind": "sunset"}}, "invalid_rule_choice", "trigger.kind"),
        ({"trigger": {"kind": "interval"}}, "invalid_rule_structure", "trigger.every_seconds"),
        ({"version": 2}, "unsupported_rule_version", None),
        ({"actions": [{"kind": "tapback"}]}, "invalid_rule_structure", "actions.0.emoji"),
    ],
)
def test_a_structure_that_cannot_be_read_names_its_field(
    api: Api, change: dict[str, Any], code: str, field: str | None
) -> None:
    response = api.call("POST", "/rules/validate", {"definition": rule(**change)})
    problem = response.json()
    assert response.status_code == 422 and problem["code"] == code
    assert [item["field"] for item in problem["errors"]] == ([field] if field else [])


def test_an_invalid_draft_can_be_saved_but_not_enabled(api: Api) -> None:
    value = rule(name="", actions=[{"kind": "tapback", "emoji": "not an emoji"}])
    value["conditions"]["items"][0]["text"] = r"(ping)\1"
    created = api.draft(value)
    issues = {item["path"]: item["code"] for item in created["check"]["issues"]}
    assert issues["name"] == "rule_name_required" and "actions.0.emoji" in issues
    assert issues["conditions.items.0.text"] == "unsupported_pattern"
    response = api.call("POST", f"/rules/{created['summary']['id']}/enable", {"revision": 1})
    assert response.status_code == 409 and response.json()["code"] == "rule_not_valid"


def test_managing_rules_does_not_allow_transmitting(api: Api) -> None:
    manager = api.credential("rules:manage")
    created = api.draft()
    path = f"/rules/{created['summary']['id']}"
    api.client.cookies.clear()
    seen = api.call("GET", path, headers=manager).json()
    assert seen["check"]["missing_permissions"] == ["messages:read", "messages:send"]
    denied = api.call("POST", f"{path}/enable", {"revision": 1}, manager)
    assert denied.status_code == 403 and denied.json()["code"] == "permission_denied"
    assert api.bench.rules.rule(created["summary"]["id"]).summary.status == "disabled"


def test_each_action_needs_its_own_permission(api: Api) -> None:
    watch = scheduled(
        trigger={"kind": "node_first_heard"}, actions=[{"kind": "watch", "watched": True}]
    )
    notify = scheduled(actions=[{"kind": "notify", "title": "Hello", "severity": "info"}])
    without_text = rule()
    without_text["conditions"]["items"] = []
    cases = [
        (scheduled(), {"radio:command"}),
        (rule(), {"messages:read", "messages:send"}),
        (without_text, {"messages:send"}),
        (watch, {"admin"}),
        (notify, set[str]()),
    ]
    credentials = {
        scope: api.credential(*(ALL_PERMISSIONS - {scope}))
        for scope in ("radio:command", "messages:read", "messages:send", "admin")
    }
    minimal = [(value, needed, api.credential("rules:manage", *needed)) for value, needed in cases]
    api.client.cookies.clear()
    for value, needed, allowed in minimal:
        body = {"definition": value}
        for scope, headers in credentials.items():
            check = api.call("POST", "/rules/validate", body, headers).json()
            assert check["missing_permissions"] == ([scope] if scope in needed else [])
        created = api.call("POST", "/rules", body, allowed).json()
        path = f"/rules/{created['summary']['id']}"
        for scope in needed:
            denied = api.call("POST", f"{path}/enable", {"revision": 1}, credentials[scope])
            assert denied.status_code == 403
        enabled = api.call("POST", f"{path}/enable", {"revision": 1}, allowed)
        assert enabled.status_code == 200, enabled.text
        api.call("POST", f"{path}/pause", {"revision": 2}, allowed)
        for scope in needed:
            denied = api.call("POST", f"{path}/resume", {"revision": 3}, credentials[scope])
            assert denied.status_code == 403


def test_observers_see_attention_and_nothing_else(api: Api) -> None:
    observer = api.credential("observe:read")
    api.client.cookies.clear()
    assert api.call("GET", "/attention", headers=observer).status_code == 200
    for method, path in (
        ("GET", "/rules"),
        ("GET", "/rules/catalog"),
        ("GET", "/rules/settings"),
        ("POST", "/attention/notice/acknowledge"),
    ):
        assert api.call(method, path, headers=observer).status_code == 403, path


def test_a_preview_stores_and_sends_nothing(api: Api) -> None:
    sample = {
        "label": "A live message",
        "node_id": SENDER_ID,
        "text": "ping",
        "receptions": [{"source_id": RADIO_A, "snr_db": 4.5}],
    }
    samples = [sample, sample, {**sample, "packet_id": 2, "ingest_class": "retained"}]
    response = api.call("POST", "/rules/preview", {"definition": rule(), "samples": samples})
    assert response.status_code == 200, response.text
    steps = response.json()["steps"]
    assert [(item["outcome"], item["reason"]) for item in steps] == [
        ("acted", None),
        ("ignored", "duplicate_input"),
        ("ignored", "retained_input"),
    ]
    (action,) = steps[0]["plan"]["actions"]
    assert action["source_id"] == RADIO_A and action["airtime_ms"] > 0
    assert not api.bench.queued()
    assert api.bench.count(RuleRunRow) == 0 and api.bench.count(RuleSignalRow) == 0


def test_run_history_links_to_the_version_and_the_command(api: Api) -> None:
    created = api.draft(message_rule())
    path = f"/rules/{created['summary']['id']}"
    api.call("POST", f"{path}/enable", {"revision": 1})
    api.bench.observe(RADIO_A, text="ping fictional-private-sentinel")
    api.bench.settle()
    response = api.call("GET", f"{path}/runs")
    assert "sentinel" not in response.text
    (run,) = response.json()["runs"]
    assert run["attempts"][0]["command_id"] == api.bench.queued()[0].id
    version = api.call("GET", f"{path}/versions/{run['version']}").json()
    assert version["definition"] == created["draft"]


def test_more_automation_needs_the_radio_permission(api: Api) -> None:
    manager = api.credential("rules:manage")
    present = api.call("GET", "/rules/settings").json()
    value = {
        "revision": present["revision"],
        "automation_paused": True,
        "source_budget_ms": present["source_budget_ms"],
        "network_budget_ms": present["network_budget_ms"],
    }
    api.client.cookies.clear()
    # Less automation is always allowed.
    paused = api.call("PUT", "/rules/settings", value, manager)
    assert paused.status_code == 200 and paused.json()["automation_paused"]
    value["revision"] = paused.json()["revision"]
    for change in (
        {"automation_paused": False},
        {"source_budget_ms": 60_000},
        {"accept_clock": True},
    ):
        response = api.call("PUT", "/rules/settings", {**value, **change}, manager)
        assert response.status_code == 403, change
    response = api.call("PUT", "/rules/settings", {**value, "source_budget_ms": 1}, manager)
    assert response.json()["code"] == "invalid_source_budget"


@pytest.mark.parametrize(
    "path,value",
    [
        ("name", "Bad \\u0000 name"),
        ("name", "Half \\ud800 pair"),
        ("scope.network_id", "network\\u0000one"),
        ("trigger.value", "1e999"),
        ("trigger.value", "-1e999"),
        ("trigger.clear_value", "9" * 400),
        ("trigger.value", "1e16"),
        ("trigger.value", "1e300"),
        ("trigger.clear_value", "-1e21"),
        ("policy.cooldown_seconds", str(2**53)),
    ],
    ids=[
        "null",
        "surrogate",
        "identifier",
        "infinite",
        "negative",
        "digits",
        "float",
        "large-float",
        "negative-float",
        "integer",
    ],
)
def test_a_value_that_storage_cannot_hold_names_its_field(api: Api, path: str, value: str) -> None:
    draft = rule(
        trigger={
            "kind": "threshold",
            "metric": "temperature",
            "direction": "above",
            "value": 310.0,
            "clear_value": 305.0,
        }
    )
    *parents, last = path.split(".")
    place = draft
    for name in parents:
        place = place[name]
    place[last] = "replaced-below"
    # The client library refuses to write such a value, but a socket does not.
    raw = value if value[-1].isdigit() else f'"{value}"'
    body = json.dumps({"definition": draft}).replace('"replaced-below"', raw)
    for target in ("/rules", "/rules/validate"):
        response = api.client.post(
            f"/api/v1{target}",
            headers={
                "Origin": ORIGIN,
                "Idempotency-Key": str(uuid4()),
                "Content-Type": "application/json",
            },
            content=body.encode(),
        )
        assert response.status_code == 422, response.text
        assert response.json()["code"] == "invalid_rule_structure"
        field = path if parents else f"rule.{path}"
        assert [item["field"] for item in response.json()["errors"]] == [field]
    assert api.bench.count(RuleRow) == 0


def test_the_largest_accepted_number_can_be_read_again(api: Api) -> None:
    trigger = {
        "kind": "threshold",
        "metric": "temperature",
        "direction": "above",
        "value": float(2**53 - 1),
        "clear_value": -float(2**53 - 1),
    }
    created = api.call("POST", "/rules", {"definition": rule(trigger=trigger)})
    assert created.status_code == 201, created.text
    saved = created.json()["summary"]["id"]
    assert [item["id"] for item in api.client.get("/api/v1/rules").json()] == [saved]
    draft = api.client.get(f"/api/v1/rules/{saved}").json()["draft"]
    assert draft["trigger"] == trigger


def _numbers(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """List the path of every number in a definition."""
    if type(value) in (int, float):
        return [] if path[-1] == "version" else [path]
    entries: list[tuple[Any, Any]] = []
    if isinstance(value, dict):
        entries = list(cast(dict[Any, Any], value).items())
    elif isinstance(value, list):
        entries = list(enumerate(cast(list[Any], value)))
    return [found for key, item in entries for found in _numbers(item, (*path, key))]


def test_no_number_in_a_draft_makes_it_unusable(api: Api) -> None:
    """A typing error in any number field leaves a draft that can be opened and corrected."""
    service = RuleService(api.bench.rules, Re2Patterns())
    for original in (rule(), scheduled(), *_templates(api)):
        for path in _numbers(original):
            for number in (-1, 0, 10**11, 2**53 - 1):
                value = deepcopy(original)
                place = value
                for key in path[:-1]:
                    place = place[key]
                place[path[-1]] = number
                service.validate(_manager(), decode_definition(value))
    value = scheduled()
    value["actions"][0]["target"]["heard_within_seconds"] = 10**11
    created = api.draft(value)
    problem = {"path": "actions.0.target.heard_within_seconds", "code": "invalid_heard_period"}
    assert problem in created["check"]["issues"]
    path = f"/rules/{created['summary']['id']}"
    assert api.call("GET", path).status_code == 200
    assert api.call("POST", f"{path}/enable", {"revision": 1}).json()["code"] == "rule_not_valid"


def test_a_preview_refuses_text_that_cannot_be_encoded(api: Api) -> None:
    body = {"definition": rule(), "samples": [{"text": "replaced-below"}]}
    response = api.client.post(
        "/api/v1/rules/preview",
        headers={"Origin": ORIGIN, "Content-Type": "application/json"},
        content=json.dumps(body).replace("replaced-below", "\\ud800").encode(),
    )
    assert response.status_code == 422, response.text


def test_the_catalog_names_the_channels_of_each_radio_that_is_turned_on(api: Api) -> None:
    api.bench.report("radio-b", radio_channel_names={"0": "Fictional", "1": "Workshop"})
    found = api.call("GET", "/rules/catalog").json()["channels"]
    assert {(item["index"], item["name"]) for item in found} == {
        (0, "Fictional"),
        (1, "Second"),
        (1, "Workshop"),
    }
    assert len({item["network_id"] for item in found}) == 1


def test_the_catalog_explains_each_unsupported_feature(api: Api) -> None:
    unsupported = api.call("GET", "/rules/catalog").json()["unsupported"]
    assert {item["feature"]: item["reason"] for item in unsupported} == {
        "time_synchronization": "remote_administration_unavailable",
        "key_maintenance": "remote_administration_unavailable",
        "remote_administration": "remote_administration_unavailable",
        "node_deletion": "node_deletion_unavailable",
        "external_enrichment": "external_provider_unavailable",
        "meshcore_transmission": "meshcore_operation_unproven",
        "meshcore_message_trigger": "meshcore_input_unavailable",
        "reception_rules": "logical_events_only",
        "direct_message": "direct_messages_unavailable",
    }


class _Overtaken(PostgresRuleRepository):
    """Let another session change a rule or the settings between the check and the change."""

    def __init__(self, bench: RuleBench, change: Callable[[], object]) -> None:
        super().__init__(bench.database, bench.clock)
        self._change_meanwhile: Callable[[], object] | None = change

    def _overtake(self) -> None:
        change, self._change_meanwhile = self._change_meanwhile, None
        if change is not None:
            change()

    def rule(self, rule_id: str) -> StoredRule:
        stored = super().rule(rule_id)
        self._overtake()
        return stored

    def settings(self) -> AutomationSettings:
        present = super().settings()
        self._overtake()
        return present


def _manager() -> Principal:
    return Principal("fictional", "session", "manager", frozenset({"rules:manage"}))


def test_a_revision_that_appears_after_the_check_is_not_enabled(bench: RuleBench) -> None:
    quiet = decode_definition(
        scheduled(actions=[{"kind": "notify", "title": "Hello", "severity": "info"}])
    )
    id = bench.rules.create(quiet, "custom", ACTOR, str(uuid4())).summary.id
    sending = decode_definition(scheduled())
    repository = _Overtaken(bench, lambda: bench.rules.save(id, 1, sending, ACTOR, str(uuid4())))
    service = RuleService(repository, Re2Patterns())
    # The caller names the next revision, which did not exist when the check read the rule.
    with pytest.raises(RuleError, match="revision_conflict"):
        service.enable(_manager(), id, 2, str(uuid4()))
    assert bench.rules.rule(id).summary.status == "disabled"
    # The same request again now meets the permission check.
    with pytest.raises(AuthError, match="permission_denied"):
        service.enable(_manager(), id, 2, str(uuid4()))


def test_a_rule_that_pauses_after_the_check_is_not_resumed(bench: RuleBench) -> None:
    stored = bench.enable(scheduled())
    id, revision = stored.summary.id, stored.summary.revision
    repository = _Overtaken(bench, lambda: bench.rules.pause(id, revision, ACTOR, str(uuid4())))
    service = RuleService(repository, Re2Patterns())
    with pytest.raises(RuleError, match="revision_conflict"):
        service.resume(_manager(), id, revision + 1, str(uuid4()))
    assert bench.rules.rule(id).summary.status == "paused"


def test_settings_that_change_after_the_check_are_not_replaced(bench: RuleBench) -> None:
    present = bench.rules.settings()
    larger = SettingsChange(False, 60_000, present.network_budget_ms)
    lower = {"source_budget_ms": 5_000}
    bench.configure(source_budget_ms=60_000)
    repository = _Overtaken(bench, lambda: bench.configure(**lower))
    service = RuleService(repository, Re2Patterns())
    # Against the budget that the check read, this is no increase. It is one afterward.
    with pytest.raises(RuleError, match="revision_conflict"):
        service.save_settings(_manager(), larger, present.revision + 2, str(uuid4()))
    assert bench.rules.settings().source_budget_ms == 5_000


def test_activity_filters_before_paging_and_counts_all_runs(api: Api) -> None:
    created = api.draft(message_rule(max_runs=1))
    assert created["check"]["estimate"]["daily_budget_ms"] > 0
    path = f"/rules/{created['summary']['id']}"
    api.call("POST", f"{path}/enable", {"revision": 1})
    api.bench.observe()
    api.bench.settle()
    summary = api.call("GET", path).json()["summary"]
    assert summary["runs_in_window"] == 1
    api.bench.observe()
    api.bench.observe()
    api.bench.settle()
    page = api.call("GET", f"{path}/runs?limit=1&outcome=acted").json()
    assert (page["acted_24h"], page["skipped_24h"], page["counts_incomplete"]) == (1, 2, False)
    assert page["next_after"] is None
    (run,) = page["runs"]
    assert run["id"] == summary["last_run"]["id"]
    for field in ("operation", "target_name"):
        assert summary["last_run"][field] == run["attempts"][0][field]
    skipped = api.call("GET", f"{path}/runs?limit=1&outcome=skipped").json()
    assert skipped["next_after"] and skipped["runs"][0]["outcome"] == "skipped"
    assert api.call("GET", f"{path}/runs?outcome=other").status_code == 422
    api.bench.clock.advance(86400)
    assert api.call("GET", path).json()["summary"]["runs_in_window"] == 0
    assert api.call("GET", f"{path}/runs").json()["acted_24h"] == 0


def test_catalog_shows_direct_radios_and_their_reported_hop_limit(api: Api) -> None:
    radios = api.call("GET", "/rules/catalog").json()["radios"]
    assert [(radio["id"], radio["hop_limit"]) for radio in radios] == [(RADIO_A, 3), ("radio-b", 3)]
