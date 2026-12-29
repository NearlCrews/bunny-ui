"""Structure, meaning, permissions, and text patterns of rule definitions."""

import json
import time
from typing import Any

import pytest
from bunnyui.domain.rule_checks import check_definition
from bunnyui.domain.rule_codec import decode_definition, encode_definition
from bunnyui.domain.rule_definition import RuleError, required_permissions
from bunnyui.domain.rule_templates import TEMPLATES

from backend.tests.rules.support import PATTERNS, compare, policy, request, rule, scheduled


def issues(value: dict[str, Any]) -> set[tuple[str, str]]:
    found = check_definition(decode_definition(value), PATTERNS.problem)
    return {(item.path, item.code) for item in found}


def text_rule(pattern: str) -> dict[str, Any]:
    items = [compare("message_text", "matches", text=pattern)]
    return rule(conditions={"kind": "group", "match": "all", "items": items})


def test_a_definition_survives_storage_unchanged() -> None:
    items = [
        {"kind": "not", "item": compare("node", "is_one_of", node_ids=["node-1"])},
        {
            "kind": "group",
            "match": "any",
            "items": [
                compare("snr_db", "at_least", number=-5),
                compare(
                    "local_time", "between", start="22:00", end="06:00", timezone="America/New_York"
                ),
            ],
        },
    ]
    first = decode_definition(rule(conditions={"kind": "group", "match": "all", "items": items}))
    stored = json.loads(json.dumps(encode_definition(first)))
    assert decode_definition(stored) == first


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"version": 2}, "unsupported_rule_version"),
        ({"enabled": True}, "unknown_rule_field:rule"),
        ({"trigger": {"kind": "webhook"}}, "invalid_rule_choice:trigger.kind"),
        ({"trigger": {"kind": "interval", "every_seconds": True}}, "invalid_rule_structure"),
        ({"actions": [{"kind": "delete_node"}]}, "invalid_rule_choice:actions.0.kind"),
        ({"actions": [request(operation="reboot")]}, "invalid_rule_choice"),
        ({"actions": [request(operation="channel_reply")]}, "invalid_rule_choice"),
        ({"actions": [{"kind": "tapback", "emoji": "👍"}] * 5}, "rule_actions_limit"),
        ({"policy": {**policy(), "ignore_budget": True}}, "unknown_rule_field:policy"),
        ({"conditions": compare("node_watched", "is", flag=True)}, "invalid_rule_choice"),
    ],
)
def test_unknown_or_unsafe_structure_is_refused(change: dict[str, Any], code: str) -> None:
    with pytest.raises(RuleError) as error:
        decode_definition(rule(**change))
    assert error.value.code.startswith(code)


def test_condition_trees_have_a_depth_and_size_limit() -> None:
    nested: dict[str, Any] = compare("node_watched", "is", flag=True)
    for _ in range(5):
        nested = {"kind": "group", "match": "all", "items": [nested]}
    with pytest.raises(RuleError, match="rule_conditions_limit"):
        decode_definition(rule(conditions=nested))
    many = [compare("node_watched", "is", flag=True)] * 30
    with pytest.raises(RuleError, match="rule_conditions_limit"):
        decode_definition(rule(conditions={"kind": "group", "match": "all", "items": many}))


def test_supported_examples_have_no_issues() -> None:
    assert issues(rule()) == set()
    assert issues(scheduled()) == set()


def test_old_rules_keep_their_saved_form_and_have_no_rate_limit() -> None:
    old = rule()
    decoded = decode_definition(old)
    assert decoded.policy.max_runs == 0
    assert decoded.policy.max_runs_window_seconds == 86_400
    assert decoded.policy.rate_limit_window is None
    assert encode_definition(decoded)["policy"] == old["policy"]


@pytest.mark.parametrize(
    ("name", "value"),
    [("max_runs", -1), ("max_runs", 101), ("max_runs_window_seconds", 7200)],
)
def test_invalid_rate_limits_name_the_field(name: str, value: int) -> None:
    assert issues(rule(policy=policy(cooldown_seconds=60, **{name: value}))) == {
        (f"policy.{name}", f"invalid_{name}")
    }


def test_only_the_event_templates_that_send_have_rate_limits() -> None:
    assert {
        item.id: (item.definition.policy.max_runs, item.definition.policy.max_runs_window_seconds)
        for item in TEMPLATES
        if item.definition.policy.max_runs
    } == {
        "test-tapback": (6, 3600),
        "returned-traceroute": (6, 86_400),
        "neighbor-traceroute": (6, 86_400),
        "new-node-details": (12, 86_400),
    }


@pytest.mark.parametrize(
    ("value", "issue"),
    [
        (rule(name="  "), ("name", "rule_name_required")),
        (rule(name="Hidden\u202etext"), ("name", "rule_name_required")),
        (rule(actions=[]), ("actions", "action_required")),
        (
            rule(trigger={"kind": "message", "channels": []}),
            ("trigger.channels", "channel_required"),
        ),
        (
            rule(trigger={"kind": "message", "channels": [8]}),
            ("trigger.channels", "invalid_channel_index"),
        ),
        (rule(policy=policy()), ("policy.cooldown_seconds", "message_cooldown_required")),
        (
            rule(actions=[{"kind": "tapback", "emoji": "ok"}]),
            ("actions.0.emoji", "invalid_tapback"),
        ),
        (
            rule(actions=[{"kind": "reply", "text": "x" * 201}]),
            ("actions.0.text", "invalid_reply"),
        ),
        (
            scheduled(actions=[{"kind": "tapback", "emoji": "👍"}]),
            ("actions.0.kind", "action_needs_message"),
        ),
        (
            scheduled(actions=[request("trigger_node")]),
            ("actions.0.target.select", "trigger_has_no_node"),
        ),
        (
            scheduled(actions=[request("nodes")]),
            ("actions.0.target.node_ids", "node_required"),
        ),
        (
            scheduled(trigger={"kind": "interval", "every_seconds": 5}),
            ("trigger.every_seconds", "invalid_interval"),
        ),
        (
            scheduled(
                trigger={"kind": "clock", "at": "24:00", "timezone": "Mars/Base", "days": []}
            ),
            ("trigger.timezone", "unknown_time_zone"),
        ),
        (
            scheduled(
                trigger={"kind": "clock", "at": "24:00", "timezone": "../etc/passwd", "days": [1]}
            ),
            ("trigger.timezone", "unknown_time_zone"),
        ),
        (
            scheduled(
                policy=policy(max_attempts=2),
                actions=[{"kind": "notify", "title": "Hi", "severity": "info"}],
            ),
            ("policy.max_attempts", "retry_needs_request"),
        ),
        (
            rule(
                trigger={
                    "kind": "threshold",
                    "metric": "battery_level",
                    "direction": "below",
                    "value": 0.2,
                    "clear_value": 0.2,
                },
                conditions={"kind": "group", "match": "all", "items": []},
                actions=[{"kind": "notify", "title": "Low battery", "severity": "warning"}],
            ),
            ("trigger.clear_value", "clear_value_required"),
        ),
        (
            scheduled(
                conditions={
                    "kind": "group",
                    "match": "all",
                    "items": [compare("message_text", "matches", text="x")],
                }
            ),
            ("conditions.items.0.field", "field_needs_message"),
        ),
        (
            rule(
                conditions={
                    "kind": "group",
                    "match": "all",
                    "items": [compare("metric", "at_most", metric="battery_level", number=0.2)],
                }
            ),
            ("conditions.items.0.max_age_seconds", "measurement_age_required"),
        ),
        (
            rule(
                conditions={
                    "kind": "group",
                    "match": "all",
                    "items": [{"kind": "group", "match": "any", "items": []}],
                }
            ),
            ("conditions.items.0", "empty_condition_group"),
        ),
    ],
)
def test_each_problem_names_its_field(value: dict[str, Any], issue: tuple[str, str]) -> None:
    assert issue in issues(value)


@pytest.mark.parametrize(
    "pattern", [r"(a)\1", "(?=ping)", "(?<!x)ping", "(unclosed", "(?>atomic)", "a{1001}"]
)
def test_unsupported_patterns_are_validation_errors(pattern: str) -> None:
    assert ("conditions.items.0.text", "unsupported_pattern") in issues(text_rule(pattern))


def test_pattern_size_is_limited() -> None:
    assert ("conditions.items.0.text", "pattern_too_long") in issues(text_rule("a" * 257))
    assert ("conditions.items.0.text", "pattern_too_complex") in issues(
        text_rule(r"((\pL{100}){100}){10}")
    ) or ("conditions.items.0.text", "unsupported_pattern") in issues(
        text_rule(r"((\pL{100}){100}){10}")
    )


def test_a_pattern_that_defeats_backtracking_stays_fast() -> None:
    started = time.perf_counter()
    assert PATTERNS.matches("^(a+)+$", "a" * 239 + "!") is False
    assert time.perf_counter() - started < 0.5


def test_enabling_needs_the_permission_of_each_action() -> None:
    assert required_permissions(decode_definition(rule())) == {"messages:send", "messages:read"}
    assert required_permissions(decode_definition(scheduled())) == {"radio:command"}
    notify = scheduled(actions=[{"kind": "notify", "title": "Hello", "severity": "info"}])
    assert required_permissions(decode_definition(notify)) == set()
