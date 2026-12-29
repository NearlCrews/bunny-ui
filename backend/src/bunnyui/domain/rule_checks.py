"""Check the meaning of a rule definition before it can be enabled.

Each check adds an issue with the path of its field, so the editor can show every problem
at once. A draft can have issues. An enabled version has none.
"""

import unicodedata
from collections.abc import Callable
from datetime import timedelta

from bunnyui.domain.command_routing import (
    DIAGNOSTICS,
    MAX_CHANNEL_INDEX,
    MAX_HOP_LIMIT,
    MAX_TAPBACK_BYTES,
    MAX_TEXT_BYTES,
)
from bunnyui.domain.rule_definition import (
    COMMAND_OUTCOMES,
    FIELD_OPERATORS,
    MAX_NAME,
    MAX_PATTERN,
    MAX_RUNS,
    MAX_TITLE,
    MESSAGE_ACTIONS,
    MESSAGE_FIELDS,
    METRICS,
    NODE_KINDS,
    RUN_LIMIT_WINDOWS,
    Action,
    ClockTrigger,
    CommandOutcomeTrigger,
    Compare,
    ConditionField,
    FreshnessTrigger,
    IntervalTrigger,
    MessageTrigger,
    NeighborTrigger,
    NodeHeardTrigger,
    NotifyAction,
    ReplyAction,
    RequestAction,
    RuleDefinition,
    RuleError,
    RuleIssue,
    SourceHealthTrigger,
    TapbackAction,
    ThresholdTrigger,
    Trigger,
    WatchAction,
    comparisons,
    empty_groups,
    local_time,
    time_zone,
)
from bunnyui.domain.sources import SourceError, identifier

MIN_INTERVAL = timedelta(minutes=1)
MAX_INTERVAL = timedelta(days=30)
MIN_RETRY_DELAY = timedelta(minutes=5)
MAX_RETRY_DELAY = timedelta(hours=24)
MAX_COOLDOWN = timedelta(days=7)
MAX_HEARD_SECONDS = 30 * 86_400
# Without a response cooldown, one busy channel would use the whole airtime budget.
MIN_MESSAGE_COOLDOWN = timedelta(seconds=30)
_BOOLEAN_FIELDS = frozenset(
    {ConditionField.NODE_WATCHED, ConditionField.NODE_OWN, ConditionField.VIA_MQTT}
)

type _Add = Callable[[str, str], None]


def printable(value: str, limit: int) -> bool:
    """Accept visible text without control characters or direction overrides."""
    return len(value.strip()) > 0 and len(value) <= limit and not _unsafe(value)


def _unsafe(value: str) -> bool:
    # A joiner is part of many emoji. Other format characters can hide or reorder text.
    return any(
        unicodedata.category(char) in {"Cc", "Cf", "Cs"} and char != "\u200d" for char in value
    )


def _is_emoji(value: str) -> bool:
    """Accept one short symbol. Letters and digits would turn a tapback into a message."""
    return (
        0 < len(value) <= 8
        and len(value.encode()) <= MAX_TAPBACK_BYTES
        and not _unsafe(value)
        and unicodedata.category(value[0]) in {"So", "Sm", "Po"}
        and ord(value[0]) > 0x7F
        and not any(char.isalnum() or char.isspace() for char in value)
    )


def _known(value: str) -> bool:
    try:
        identifier(value)
    except SourceError:
        return False
    return True


def _check_local(add: _Add, value: str | None, path: str) -> None:
    try:
        local_time(value or "")
    except RuleError as error:
        add(path, error.code)


def _check_zone(add: _Add, value: str | None, path: str) -> None:
    try:
        time_zone(value or "")
    except RuleError as error:
        add(path, error.code)


def _check_range(
    add: _Add, value: int | float, low: float, high: float, path: str, code: str
) -> None:
    # A value that is not a number fails both comparisons.
    if not low <= value <= high:
        add(path, code)


def _check_channels(add: _Add, channels: tuple[int, ...], path: str) -> None:
    if not channels:
        add(path, "channel_required")
    if len(set(channels)) != len(channels) or any(
        not 0 <= item <= MAX_CHANNEL_INDEX for item in channels
    ):
        add(path, "invalid_channel_index")


def _check_trigger(trigger: Trigger, add: _Add) -> None:
    match trigger:
        case IntervalTrigger():
            _check_range(
                add,
                trigger.every_seconds,
                MIN_INTERVAL.total_seconds(),
                MAX_INTERVAL.total_seconds(),
                "trigger.every_seconds",
                "invalid_interval",
            )
        case ClockTrigger():
            _check_local(add, trigger.at, "trigger.at")
            _check_zone(add, trigger.timezone, "trigger.timezone")
            if not trigger.days:
                add("trigger.days", "day_required")
            if len(set(trigger.days)) != len(trigger.days) or any(
                not 0 <= day <= 6 for day in trigger.days
            ):
                add("trigger.days", "invalid_day")
        case MessageTrigger():
            _check_channels(add, trigger.channels, "trigger.channels")
        case FreshnessTrigger():
            # Many nodes report only every few hours, so a shorter time is noise.
            _check_range(
                add,
                trigger.after_seconds,
                900,
                30 * 86_400,
                "trigger.after_seconds",
                "invalid_freshness_period",
            )
        case ThresholdTrigger():
            if trigger.metric not in METRICS:
                add("trigger.metric", "unknown_metric")
            _check_range(add, trigger.value, -1e9, 1e9, "trigger.value", "invalid_threshold")
            _check_range(
                add, trigger.clear_value, -1e9, 1e9, "trigger.clear_value", "invalid_threshold"
            )
            # The two values must differ, or noise at the limit would fire again and again.
            beyond = (
                trigger.clear_value < trigger.value
                if trigger.direction == "above"
                else trigger.clear_value > trigger.value
            )
            if not beyond:
                add("trigger.clear_value", "clear_value_required")
        case SourceHealthTrigger():
            _check_range(
                add, trigger.for_seconds, 90, 86_400, "trigger.for_seconds", "invalid_health_period"
            )
        case CommandOutcomeTrigger():
            if not trigger.outcomes or any(
                item not in COMMAND_OUTCOMES for item in trigger.outcomes
            ):
                add("trigger.outcomes", "invalid_command_outcome")
            if any(item not in DIAGNOSTICS for item in trigger.operations):
                add("trigger.operations", "unsupported_operation")
        case NodeHeardTrigger() | NeighborTrigger():
            pass


def _check_node_ids(add: _Add, node_ids: tuple[str, ...], path: str) -> None:
    if not node_ids:
        add(path, "node_required")
    if len(set(node_ids)) != len(node_ids) or not all(_known(item) for item in node_ids):
        add(path, "invalid_node_id")


def _check_comparison(
    item: Compare,
    path: str,
    trigger: Trigger,
    pattern_problem: Callable[[str], str | None],
    add: _Add,
) -> None:
    if item.operator not in FIELD_OPERATORS[item.field]:
        add(f"{path}.operator", "invalid_operator")
    if item.field in MESSAGE_FIELDS and trigger.kind != "message":
        add(f"{path}.field", "field_needs_message")
    elif item.field is not ConditionField.LOCAL_TIME and trigger.kind not in NODE_KINDS:
        add(f"{path}.field", "field_needs_node")
    if item.field is ConditionField.MESSAGE_TEXT:
        if not item.text:
            add(f"{path}.text", "pattern_required")
        elif len(item.text) > MAX_PATTERN:
            add(f"{path}.text", "pattern_too_long")
        elif (problem := pattern_problem(item.text)) is not None:
            add(f"{path}.text", problem)
    elif item.field is ConditionField.NODE:
        _check_node_ids(add, item.node_ids, f"{path}.node_ids")
    elif item.field in _BOOLEAN_FIELDS:
        if item.flag is None:
            add(f"{path}.flag", "value_required")
    elif item.field is ConditionField.LOCAL_TIME:
        _check_local(add, item.start, f"{path}.start")
        _check_local(add, item.end, f"{path}.end")
        _check_zone(add, item.timezone, f"{path}.timezone")
        if item.start is not None and item.start == item.end:
            add(f"{path}.end", "empty_time_range")
    else:
        if item.number is None or not abs(item.number) <= 1e9:
            add(f"{path}.number", "value_required")
        if item.field is ConditionField.METRIC:
            if item.metric not in METRICS:
                add(f"{path}.metric", "unknown_metric")
            _check_range(
                add,
                item.max_age_seconds or 0,
                60,
                30 * 86_400,
                f"{path}.max_age_seconds",
                "measurement_age_required",
            )


def _check_action(action: Action, path: str, trigger: Trigger, add: _Add) -> None:
    match action:
        case RequestAction():
            _check_range(
                add,
                action.channel_index,
                0,
                MAX_CHANNEL_INDEX,
                f"{path}.channel_index",
                "invalid_channel_index",
            )
            if action.hop_limit is not None:
                _check_range(
                    add,
                    action.hop_limit,
                    0,
                    MAX_HOP_LIMIT,
                    f"{path}.hop_limit",
                    "invalid_hop_limit",
                )
            target = action.target
            if target.select == "trigger_node" and trigger.kind not in NODE_KINDS:
                add(f"{path}.target.select", "trigger_has_no_node")
            if target.select == "nodes":
                _check_node_ids(add, target.node_ids, f"{path}.target.node_ids")
            elif target.node_ids:
                add(f"{path}.target.node_ids", "nodes_not_used")
            _check_range(
                add,
                target.heard_within_seconds,
                60,
                MAX_HEARD_SECONDS,
                f"{path}.target.heard_within_seconds",
                "invalid_heard_period",
            )
        case TapbackAction() | ReplyAction():
            if trigger.kind != "message":
                add(f"{path}.kind", "action_needs_message")
            if isinstance(action, TapbackAction):
                if not _is_emoji(action.emoji):
                    add(f"{path}.emoji", "invalid_tapback")
            elif not action.text.strip():
                add(f"{path}.text", "reply_required")
            elif len(action.text.encode()) > MAX_TEXT_BYTES or _unsafe(action.text):
                add(f"{path}.text", "invalid_reply")
        case NotifyAction():
            if not printable(action.title, MAX_TITLE):
                add(f"{path}.title", "notification_title_required")
        case WatchAction():
            if trigger.kind not in NODE_KINDS:
                add(f"{path}.kind", "trigger_has_no_node")


def _check_policy(definition: RuleDefinition, add: _Add) -> None:
    policy, trigger = definition.policy, definition.trigger
    limits = (
        ("cooldown_seconds", policy.cooldown_seconds, 0, MAX_COOLDOWN.total_seconds()),
        ("max_responders", policy.max_responders, 1, 4),
        ("max_targets", policy.max_targets, 1, 10),
        ("max_attempts", policy.max_attempts, 1, 3),
        ("max_runs", policy.max_runs, 0, MAX_RUNS),
        (
            "retry_delay_seconds",
            policy.retry_delay_seconds,
            MIN_RETRY_DELAY.total_seconds(),
            MAX_RETRY_DELAY.total_seconds(),
        ),
        ("priority", policy.priority, 0, 9),
    )
    for name, value, low, high in limits:
        _check_range(add, value, low, high, f"policy.{name}", f"invalid_{name}")
    if policy.max_runs_window_seconds not in RUN_LIMIT_WINDOWS:
        add("policy.max_runs_window_seconds", "invalid_max_runs_window_seconds")
    if (
        trigger.kind == "message"
        and definition.transmits
        and policy.cooldown_seconds < MIN_MESSAGE_COOLDOWN.total_seconds()
    ):
        add("policy.cooldown_seconds", "message_cooldown_required")
    if policy.cooldown_scope == "node" and trigger.kind not in NODE_KINDS:
        add("policy.cooldown_scope", "trigger_has_no_node")
    if policy.max_attempts > 1 and not any(item.kind == "request" for item in definition.actions):
        add("policy.max_attempts", "retry_needs_request")


def check_definition(
    definition: RuleDefinition, pattern_problem: Callable[[str], str | None]
) -> tuple[RuleIssue, ...]:
    """Return everything that prevents this rule from being enabled.

    `pattern_problem` compiles a text pattern and names what is wrong with it, or returns
    None. Existence of the named network, sources, and nodes is a separate, stored fact.
    """
    issues: list[RuleIssue] = []

    def add(path: str, code: str) -> None:
        issue = RuleIssue(path, code)
        if issue not in issues:
            issues.append(issue)

    if not printable(definition.name, MAX_NAME):
        add("name", "rule_name_required")
    if not _known(definition.scope.network_id):
        add("scope.network_id", "network_required")
    sources = definition.scope.source_ids
    if len(set(sources)) != len(sources) or not all(_known(item) for item in sources):
        add("scope.source_ids", "invalid_source_id")
    _check_trigger(definition.trigger, add)
    for path, item in comparisons(definition):
        _check_comparison(item, path, definition.trigger, pattern_problem, add)
    if definition.conditions.items:
        for path in empty_groups(definition.conditions, "conditions"):
            add(path, "empty_condition_group")
    if not definition.actions:
        add("actions", "action_required")
    for index, action in enumerate(definition.actions):
        _check_action(action, f"actions.{index}", definition.trigger, add)
    if sum(item.kind in MESSAGE_ACTIONS for item in definition.actions) > 1:
        add("actions", "one_message_action")
    _check_policy(definition, add)
    return tuple(issues)
