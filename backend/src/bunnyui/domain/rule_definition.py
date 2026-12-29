"""The versioned, declarative form of one rule, and what it needs.

A definition holds only data. `rule_codec` checks its structure, and `rule_checks` checks its
meaning. A draft can fail the second check, because an owner can save unfinished work.
Nothing here evaluates an event, reads storage, or transmits.
"""

from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from typing import Literal
from zoneinfo import ZoneInfo

from bunnyui.domain.command_routing import (
    Operation,
)

DEFINITION_VERSION = 1
MAX_NAME = 80
MAX_TITLE = 120
MAX_PATTERN = 256
MAX_CONDITION_DEPTH = 4
MAX_CONDITIONS = 24
MAX_ACTIONS = 4
MAX_NODES = 50
MAX_SOURCES = 16
MAX_RUNS = 100
HOUR_SECONDS = 3_600
DAY_SECONDS = 86_400
RUN_LIMIT_WINDOWS = (HOUR_SECONDS, DAY_SECONDS)

METRICS: dict[str, str] = {
    "battery_level": "1",
    "voltage": "V",
    "channel_utilization": "1",
    "air_util_tx": "1",
    "uptime": "s",
    "temperature": "K",
    "relative_humidity": "1",
    "pressure": "Pa",
}
COMMAND_OUTCOMES = (
    "completed",
    "no_response",
    "rejected",
    "outcome_unknown",
    "expired",
    "canceled",
)


class RuleError(ValueError):
    """A rule value or change is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class RuleIssue:
    """One problem that prevents a draft from being enabled, and the field that has it."""

    path: str
    code: str


@dataclass(frozen=True)
class IntervalTrigger:
    every_seconds: int
    kind: Literal["interval"] = "interval"


@dataclass(frozen=True)
class ClockTrigger:
    # A local time of day, as "HH:MM".
    at: str
    timezone: str
    # Monday is 0. Empty is not allowed when the rule is enabled.
    days: tuple[int, ...]
    kind: Literal["clock"] = "clock"


@dataclass(frozen=True)
class MessageTrigger:
    """One logical channel message, however many sources heard it."""

    channels: tuple[int, ...]
    kind: Literal["message"] = "message"


@dataclass(frozen=True)
class NodeHeardTrigger:
    kind: Literal["node_first_heard"] = "node_first_heard"


@dataclass(frozen=True)
class NeighborTrigger:
    kind: Literal["neighbor_first_reported"] = "neighbor_first_reported"


@dataclass(frozen=True)
class FreshnessTrigger:
    change: Literal["silent", "returned"]
    after_seconds: int
    kind: Literal["freshness"] = "freshness"


@dataclass(frozen=True)
class ThresholdTrigger:
    """Fire when a metric crosses `value`, and again only after it passes `clear_value`."""

    metric: str
    direction: Literal["above", "below"]
    value: float
    clear_value: float
    kind: Literal["threshold"] = "threshold"


@dataclass(frozen=True)
class SourceHealthTrigger:
    change: Literal["stopped", "recovered"]
    for_seconds: int
    kind: Literal["source_health"] = "source_health"


@dataclass(frozen=True)
class CommandOutcomeTrigger:
    outcomes: tuple[str, ...]
    operations: tuple[str, ...]
    kind: Literal["command_outcome"] = "command_outcome"


type Trigger = (
    IntervalTrigger
    | ClockTrigger
    | MessageTrigger
    | NodeHeardTrigger
    | NeighborTrigger
    | FreshnessTrigger
    | ThresholdTrigger
    | SourceHealthTrigger
    | CommandOutcomeTrigger
)
SCHEDULE_KINDS = frozenset({"interval", "clock"})
# These triggers name the node that caused them.
NODE_KINDS = frozenset(
    {
        "message",
        "node_first_heard",
        "neighbor_first_reported",
        "freshness",
        "threshold",
        "command_outcome",
    }
)


class ConditionField(StrEnum):
    MESSAGE_TEXT = "message_text"
    NODE = "node"
    NODE_WATCHED = "node_watched"
    # One of the radios that this installation is connected to.
    NODE_OWN = "node_own"
    HOPS_AWAY = "hops_away"
    SNR_DB = "snr_db"
    RSSI_DBM = "rssi_dbm"
    VIA_MQTT = "via_mqtt"
    LAST_HEARD_SECONDS = "last_heard_seconds"
    METRIC = "metric"
    LOCAL_TIME = "local_time"


NUMBER_OPERATORS = ("less_than", "at_most", "at_least", "greater_than")
FIELD_OPERATORS: dict[ConditionField, tuple[str, ...]] = {
    ConditionField.MESSAGE_TEXT: ("matches",),
    ConditionField.NODE: ("is_one_of",),
    ConditionField.NODE_WATCHED: ("is",),
    ConditionField.NODE_OWN: ("is",),
    ConditionField.HOPS_AWAY: NUMBER_OPERATORS,
    ConditionField.SNR_DB: NUMBER_OPERATORS,
    ConditionField.RSSI_DBM: NUMBER_OPERATORS,
    ConditionField.VIA_MQTT: ("is",),
    ConditionField.LAST_HEARD_SECONDS: NUMBER_OPERATORS,
    ConditionField.METRIC: NUMBER_OPERATORS,
    ConditionField.LOCAL_TIME: ("between",),
}
MESSAGE_FIELDS = frozenset(
    {
        ConditionField.MESSAGE_TEXT,
        ConditionField.HOPS_AWAY,
        ConditionField.SNR_DB,
        ConditionField.RSSI_DBM,
        ConditionField.VIA_MQTT,
    }
)


@dataclass(frozen=True)
class Compare:
    """One typed comparison. A missing or old measurement is unknown, and never matches."""

    field: ConditionField
    operator: str
    # One kind of value for each field, checked by `check_definition`.
    text: str | None = None
    number: float | None = None
    flag: bool | None = None
    node_ids: tuple[str, ...] = ()
    metric: str | None = None
    max_age_seconds: int | None = None
    # Local times as "HH:MM". A range that ends before it starts passes midnight.
    start: str | None = None
    end: str | None = None
    timezone: str | None = None
    kind: Literal["compare"] = "compare"


@dataclass(frozen=True)
class Group:
    match: Literal["all", "any"]
    items: tuple[Condition, ...]
    kind: Literal["group"] = "group"


@dataclass(frozen=True)
class Negate:
    item: Condition
    kind: Literal["not"] = "not"


type Condition = Compare | Group | Negate


@dataclass(frozen=True)
class Target:
    """Which nodes a request is sent to."""

    select: Literal["trigger_node", "nodes", "watched", "heard"]
    node_ids: tuple[str, ...] = ()
    # Only nodes that a source heard within this time are targets.
    heard_within_seconds: int = 86_400


@dataclass(frozen=True)
class RequestAction:
    operation: Operation
    target: Target
    channel_index: int = 0
    # None uses the radio's configured hop limit. A larger value is always refused.
    hop_limit: int | None = None
    kind: Literal["request"] = "request"


@dataclass(frozen=True)
class TapbackAction:
    emoji: str
    kind: Literal["tapback"] = "tapback"


@dataclass(frozen=True)
class ReplyAction:
    """A fixed text. It never repeats any part of the message that caused it."""

    text: str
    kind: Literal["reply"] = "reply"


@dataclass(frozen=True)
class NotifyAction:
    title: str
    severity: Literal["info", "warning", "critical"] = "info"
    kind: Literal["notify"] = "notify"


@dataclass(frozen=True)
class WatchAction:
    watched: bool
    kind: Literal["watch"] = "watch"


type Action = RequestAction | TapbackAction | ReplyAction | NotifyAction | WatchAction
MESSAGE_ACTIONS = frozenset({"tapback", "reply"})
TRANSMITTING_ACTIONS = MESSAGE_ACTIONS | {"request"}


@dataclass(frozen=True)
class Policy:
    cooldown_seconds: int = 0
    cooldown_scope: Literal["rule", "node"] = "rule"
    max_responders: int = 1
    max_targets: int = 1
    max_attempts: int = 1
    retry_delay_seconds: int = 900
    # Higher values use the shared airtime budget first.
    priority: int = 5
    allow_mqtt_input: bool = False
    max_runs: int = 0
    max_runs_window_seconds: int = DAY_SECONDS

    @property
    def rate_limit_window(self) -> timedelta | None:
        if 0 < self.max_runs <= MAX_RUNS and self.max_runs_window_seconds in RUN_LIMIT_WINDOWS:
            return timedelta(seconds=self.max_runs_window_seconds)
        return None


@dataclass(frozen=True)
class Scope:
    network_id: str
    # Empty means every eligible source of the network. The order is a preference.
    source_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class RuleDefinition:
    name: str
    scope: Scope
    trigger: Trigger
    conditions: Group
    actions: tuple[Action, ...]
    policy: Policy = Policy()
    version: int = DEFINITION_VERSION

    @property
    def transmits(self) -> bool:
        return any(action.kind in TRANSMITTING_ACTIONS for action in self.actions)

    @property
    def reads_text(self) -> bool:
        return any(compare.field is ConditionField.MESSAGE_TEXT for _, compare in comparisons(self))


def comparisons(definition: RuleDefinition) -> Iterator[tuple[str, Compare]]:
    """Visit every comparison with the path that a validation issue uses."""

    def visit(item: Condition, path: str) -> Iterator[tuple[str, Compare]]:
        if isinstance(item, Compare):
            yield path, item
        elif isinstance(item, Negate):
            yield from visit(item.item, f"{path}.item")
        else:
            for index, child in enumerate(item.items):
                yield from visit(child, f"{path}.items.{index}")

    return visit(definition.conditions, "conditions")


def empty_groups(item: Condition, path: str) -> Iterator[str]:
    """Find nested groups without conditions. Only the root group can be empty."""
    if isinstance(item, Negate):
        yield from empty_groups(item.item, f"{path}.item")
    elif isinstance(item, Group):
        if not item.items:
            yield path
        for index, child in enumerate(item.items):
            yield from empty_groups(child, f"{path}.items.{index}")


def required_permissions(definition: RuleDefinition) -> frozenset[str]:
    """Name every permission that enabling this rule needs, besides `rules:manage`."""
    needed: set[str] = set()
    for action in definition.actions:
        if action.kind == "request":
            needed.add("radio:command")
        elif action.kind in MESSAGE_ACTIONS:
            needed.add("messages:send")
        elif action.kind == "watch":
            needed.add("admin")
    if definition.reads_text:
        needed.add("messages:read")
    return frozenset(needed)


def local_time(value: str) -> tuple[int, int]:
    hour, separator, minute = value.partition(":")
    if (
        separator != ":"
        or len(hour) != 2
        or len(minute) != 2
        or not (hour + minute).isascii()
        or not (hour + minute).isdigit()
        or not (int(hour) < 24 and int(minute) < 60)
    ):
        raise RuleError("invalid_local_time")
    return int(hour), int(minute)


def time_zone(value: str) -> ZoneInfo:
    try:
        return ZoneInfo(value)
    except (KeyError, ValueError, OSError) as error:
        # A missing key raises a KeyError subclass, and a directory name an OSError.
        raise RuleError("unknown_time_zone") from error
