"""Convert a rule definition to and from its JSON form.

Every reader refuses unknown keys, so a stored or imported rule never carries a setting
that this version silently ignores.
"""

from dataclasses import asdict
from enum import StrEnum
from math import isfinite
from typing import Any, cast

from bunnyui.domain.command_routing import DIAGNOSTICS, MAX_CHANNEL_INDEX, Operation
from bunnyui.domain.rule_definition import (
    COMMAND_OUTCOMES,
    DAY_SECONDS,
    DEFINITION_VERSION,
    MAX_ACTIONS,
    MAX_CONDITION_DEPTH,
    MAX_CONDITIONS,
    MAX_NODES,
    MAX_SOURCES,
    Action,
    ClockTrigger,
    CommandOutcomeTrigger,
    Compare,
    Condition,
    ConditionField,
    FreshnessTrigger,
    Group,
    IntervalTrigger,
    MessageTrigger,
    Negate,
    NeighborTrigger,
    NodeHeardTrigger,
    NotifyAction,
    Policy,
    ReplyAction,
    RequestAction,
    RuleDefinition,
    RuleError,
    Scope,
    SourceHealthTrigger,
    TapbackAction,
    Target,
    ThresholdTrigger,
    Trigger,
    WatchAction,
)

# The largest integer that every JSON reader keeps exact.
MAX_INTEGER = 2**53 - 1


def _object(value: object, path: str, allowed: set[str]) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuleError(f"invalid_rule_structure:{path}")
    data = cast(dict[object, Any], value)
    if any(not isinstance(key, str) or key not in allowed for key in data):
        raise RuleError(f"unknown_rule_field:{path}")
    return cast(dict[str, Any], data)


def _kind(value: object) -> object:
    return cast(dict[str, Any], value).get("kind") if isinstance(value, dict) else None


def storable_text(value: str) -> bool:
    """Refuse a null character and half of a surrogate pair, which no database text holds."""
    return not any(char == "\0" or "\ud800" <= char <= "\udfff" for char in value)


def _storable(value: object) -> bool:
    """Refuse what the database or a browser cannot hold exactly."""
    match value:
        case str():
            return storable_text(value)
        case int():
            return abs(value) <= MAX_INTEGER
        case float():
            # The database returns a large float as an integer, which must stay readable.
            return isfinite(value) and abs(value) <= MAX_INTEGER
        case _:
            return True


def _read[T](
    data: dict[str, Any], key: str, kind: type[T], path: str, *, default: T | None = None
) -> T:
    value = data.get(key, default)
    if not _storable(value):
        raise RuleError(f"invalid_rule_structure:{path}.{key}")
    # An exact type check excludes booleans, which Python accepts as integers.
    if kind is float and type(value) is int:
        value = float(value)
    if type(value) is not kind:
        raise RuleError(f"invalid_rule_structure:{path}.{key}")
    return cast(T, value)


def _optional[T](data: dict[str, Any], key: str, kind: type[T], path: str) -> T | None:
    return None if data.get(key) is None else _read(data, key, kind, path)


def _list[T](data: dict[str, Any], key: str, kind: type[T], path: str, limit: int) -> tuple[T, ...]:
    values = data.get(key)
    if not isinstance(values, (list, tuple)):
        raise RuleError(f"invalid_rule_structure:{path}.{key}")
    items = cast(list[object], list(cast(Any, values)))
    if len(items) > limit or any(type(item) is not kind or not _storable(item) for item in items):
        raise RuleError(f"invalid_rule_structure:{path}.{key}")
    return tuple(cast(list[T], items))


def _choice(data: dict[str, Any], key: str, choices: tuple[str, ...], path: str) -> Any:
    value = _read(data, key, str, path)
    if value not in choices:
        raise RuleError(f"invalid_rule_choice:{path}.{key}")
    return value


def _trigger(value: object) -> Trigger:
    path = "trigger"
    kind = _kind(value)
    match kind:
        case "interval":
            data = _object(value, path, {"kind", "every_seconds"})
            return IntervalTrigger(_read(data, "every_seconds", int, path))
        case "clock":
            data = _object(value, path, {"kind", "at", "timezone", "days"})
            return ClockTrigger(
                _read(data, "at", str, path),
                _read(data, "timezone", str, path),
                _list(data, "days", int, path, 7),
            )
        case "message":
            data = _object(value, path, {"kind", "channels"})
            return MessageTrigger(_list(data, "channels", int, path, MAX_CHANNEL_INDEX + 1))
        case "node_first_heard":
            _object(value, path, {"kind"})
            return NodeHeardTrigger()
        case "neighbor_first_reported":
            _object(value, path, {"kind"})
            return NeighborTrigger()
        case "freshness":
            data = _object(value, path, {"kind", "change", "after_seconds"})
            return FreshnessTrigger(
                _choice(data, "change", ("silent", "returned"), path),
                _read(data, "after_seconds", int, path),
            )
        case "threshold":
            data = _object(value, path, {"kind", "metric", "direction", "value", "clear_value"})
            return ThresholdTrigger(
                _read(data, "metric", str, path),
                _choice(data, "direction", ("above", "below"), path),
                _read(data, "value", float, path),
                _read(data, "clear_value", float, path),
            )
        case "source_health":
            data = _object(value, path, {"kind", "change", "for_seconds"})
            return SourceHealthTrigger(
                _choice(data, "change", ("stopped", "recovered"), path),
                _read(data, "for_seconds", int, path),
            )
        case "command_outcome":
            data = _object(value, path, {"kind", "outcomes", "operations"})
            return CommandOutcomeTrigger(
                _list(data, "outcomes", str, path, len(COMMAND_OUTCOMES)),
                _list(data, "operations", str, path, len(DIAGNOSTICS)),
            )
        case _:
            raise RuleError("invalid_rule_choice:trigger.kind")


_COMPARE_KEYS = {
    "kind",
    "field",
    "operator",
    "text",
    "number",
    "flag",
    "node_ids",
    "metric",
    "max_age_seconds",
    "start",
    "end",
    "timezone",
}


def _condition(value: object, path: str, depth: int, count: list[int]) -> Condition:
    count[0] += 1
    if depth > MAX_CONDITION_DEPTH or count[0] > MAX_CONDITIONS:
        raise RuleError("rule_conditions_limit")
    kind = _kind(value)
    if kind == "group":
        data = _object(value, path, {"kind", "match", "items"})
        items = data.get("items")
        if not isinstance(items, (list, tuple)):
            raise RuleError(f"invalid_rule_structure:{path}.items")
        children = cast(list[object], list(cast(Any, items)))
        return Group(
            _choice(data, "match", ("all", "any"), path),
            tuple(
                _condition(child, f"{path}.items.{index}", depth + 1, count)
                for index, child in enumerate(children)
            ),
        )
    if kind == "not":
        data = _object(value, path, {"kind", "item"})
        return Negate(_condition(data.get("item"), f"{path}.item", depth + 1, count))
    if kind != "compare":
        raise RuleError(f"invalid_rule_choice:{path}.kind")
    data = _object(value, path, _COMPARE_KEYS)
    return Compare(
        field=ConditionField(_choice(data, "field", tuple(ConditionField), path)),
        operator=_read(data, "operator", str, path),
        text=_optional(data, "text", str, path),
        number=_optional(data, "number", float, path),
        flag=_optional(data, "flag", bool, path),
        node_ids=_list(data, "node_ids", str, path, MAX_NODES) if data.get("node_ids") else (),
        metric=_optional(data, "metric", str, path),
        max_age_seconds=_optional(data, "max_age_seconds", int, path),
        start=_optional(data, "start", str, path),
        end=_optional(data, "end", str, path),
        timezone=_optional(data, "timezone", str, path),
    )


def _action(value: object, path: str) -> Action:
    kind = _kind(value)
    match kind:
        case "request":
            data = _object(
                value, path, {"kind", "operation", "target", "channel_index", "hop_limit"}
            )
            place = f"{path}.target"
            target = _object(
                data.get("target"), place, {"select", "node_ids", "heard_within_seconds"}
            )
            return RequestAction(
                Operation(
                    _choice(data, "operation", tuple(item.value for item in DIAGNOSTICS), path)
                ),
                Target(
                    _choice(target, "select", ("trigger_node", "nodes", "watched", "heard"), place),
                    _list(target, "node_ids", str, place, MAX_NODES)
                    if target.get("node_ids")
                    else (),
                    _read(target, "heard_within_seconds", int, place),
                ),
                _read(data, "channel_index", int, path),
                _optional(data, "hop_limit", int, path),
            )
        case "tapback":
            data = _object(value, path, {"kind", "emoji"})
            return TapbackAction(_read(data, "emoji", str, path))
        case "reply":
            data = _object(value, path, {"kind", "text"})
            return ReplyAction(_read(data, "text", str, path))
        case "notify":
            data = _object(value, path, {"kind", "title", "severity"})
            return NotifyAction(
                _read(data, "title", str, path),
                _choice(data, "severity", ("info", "warning", "critical"), path),
            )
        case "watch":
            data = _object(value, path, {"kind", "watched"})
            return WatchAction(_read(data, "watched", bool, path))
        case _:
            raise RuleError(f"invalid_rule_choice:{path}.kind")


def decode_definition(value: object) -> RuleDefinition:
    """Read the stored or submitted form. The result can still fail `check_definition`."""
    data = _object(
        value, "rule", {"version", "name", "scope", "trigger", "conditions", "actions", "policy"}
    )
    if data.get("version") != DEFINITION_VERSION:
        raise RuleError("unsupported_rule_version")
    scope = _object(data.get("scope"), "scope", {"network_id", "source_ids"})
    policy = _object(
        data.get("policy"),
        "policy",
        {
            "cooldown_seconds",
            "cooldown_scope",
            "max_responders",
            "max_runs",
            "max_runs_window_seconds",
            "max_targets",
            "max_attempts",
            "retry_delay_seconds",
            "priority",
            "allow_mqtt_input",
        },
    )
    conditions = _condition(data.get("conditions"), "conditions", 1, [0])
    if not isinstance(conditions, Group):
        raise RuleError("invalid_rule_choice:conditions.kind")
    actions = data.get("actions")
    if not isinstance(actions, (list, tuple)):
        raise RuleError("invalid_rule_structure:actions")
    listed = cast(list[object], list(cast(Any, actions)))
    if len(listed) > MAX_ACTIONS:
        raise RuleError("rule_actions_limit")
    return RuleDefinition(
        name=_read(data, "name", str, "rule"),
        scope=Scope(
            _read(scope, "network_id", str, "scope"),
            _list(scope, "source_ids", str, "scope", MAX_SOURCES),
        ),
        trigger=_trigger(data.get("trigger")),
        conditions=conditions,
        actions=tuple(_action(item, f"actions.{index}") for index, item in enumerate(listed)),
        policy=Policy(
            _read(policy, "cooldown_seconds", int, "policy"),
            _choice(policy, "cooldown_scope", ("rule", "node"), "policy"),
            _read(policy, "max_responders", int, "policy"),
            _read(policy, "max_targets", int, "policy"),
            _read(policy, "max_attempts", int, "policy"),
            _read(policy, "retry_delay_seconds", int, "policy"),
            _read(policy, "priority", int, "policy"),
            _read(policy, "allow_mqtt_input", bool, "policy"),
            max_runs=_read(policy, "max_runs", int, "policy", default=0),
            max_runs_window_seconds=_read(
                policy, "max_runs_window_seconds", int, "policy", default=DAY_SECONDS
            ),
        ),
    )


def encode_definition(definition: RuleDefinition) -> dict[str, Any]:
    """Return the canonical JSON form, with lists in place of tuples."""

    def plain(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: plain(item) for key, item in cast(dict[str, Any], value).items()}
        if isinstance(value, (list, tuple)):
            return [plain(item) for item in cast(list[Any], value)]
        return value.value if isinstance(value, StrEnum) else value

    data = asdict(definition)
    policy = data["policy"]
    # Keep the saved form of an unlimited rule stable for versions and request keys.
    if definition.policy.max_runs == 0:
        del policy["max_runs"]
    if definition.policy.max_runs_window_seconds == DAY_SECONDS:
        del policy["max_runs_window_seconds"]
    return plain(data)
