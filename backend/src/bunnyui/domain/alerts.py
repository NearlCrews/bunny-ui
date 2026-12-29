"""Alerts: rules that only show a notice, built from two plain choices.

BunnyUI adds three of them with the first connection of a network. Every alert is an ordinary
rule, so the rule editor shows it, and the rule engine runs it. None of them transmits.
"""

import unicodedata
from dataclasses import dataclass
from typing import Literal

from bunnyui.domain.command_routing import MAX_CHANNEL_INDEX
from bunnyui.domain.observations import Protocol
from bunnyui.domain.rule_definition import (
    MAX_NAME,
    METRICS,
    Compare,
    ConditionField,
    FreshnessTrigger,
    Group,
    MessageTrigger,
    Negate,
    NodeHeardTrigger,
    NotifyAction,
    Policy,
    RuleDefinition,
    RuleError,
    Scope,
    SourceHealthTrigger,
    ThresholdTrigger,
    Trigger,
)
from bunnyui.domain.rule_views import RuleStatus

type AlertKind = Literal["battery", "quiet", "connection"]
type AlertEvent = Literal["quiet", "battery", "first_heard", "message"]
# The person's own radios and those that they watch, every radio, or one of them.
type AlertRadios = Literal["mine", "any", "one"]

DEFAULT_KINDS: tuple[AlertKind, ...] = ("battery", "quiet", "connection")
QUIET_SECONDS = 6 * 3600
# A restart of a radio or of BunnyUI takes less.
LOST_SECONDS = 600

# A notice sends nothing, so a radio that only an MQTT server hears counts too.
_POLICY = Policy(allow_mqtt_input=True)
_OWN = Compare(ConditionField.NODE_OWN, "is", flag=True)
_WATCHED = Compare(ConditionField.NODE_WATCHED, "is", flag=True)
_EVENTS: dict[AlertEvent, tuple[Trigger, NotifyAction]] = {
    "battery": (
        ThresholdTrigger("battery_level", "below", 0.2, 0.3),
        NotifyAction("Battery is low", "warning"),
    ),
    "quiet": (
        FreshnessTrigger("silent", QUIET_SECONDS),
        NotifyAction("Not heard for 6 hours", "warning"),
    ),
    "first_heard": (NodeHeardTrigger(), NotifyAction("Heard for the first time")),
    "message": (
        MessageTrigger(tuple(range(MAX_CHANNEL_INDEX + 1))),
        NotifyAction("Sent a message"),
    ),
}
_NAMES: dict[tuple[AlertEvent, AlertRadios], str] = {
    ("battery", "mine"): "A battery runs low",
    ("battery", "any"): "Any battery runs low",
    ("battery", "one"): "{} runs low on battery",
    ("quiet", "mine"): "A radio goes quiet",
    ("quiet", "any"): "Any radio goes quiet",
    ("quiet", "one"): "{} goes quiet",
    ("first_heard", "any"): "A new radio appears",
    ("message", "mine"): "A radio you watch sends a message",
    ("message", "any"): "Any radio sends a message",
    ("message", "one"): "{} sends a message",
}


@dataclass(frozen=True)
class Alert:
    """One alert as the alerts page shows it. The words come from what the rule does."""

    id: str
    revision: int
    name: str
    detail: str | None
    status: RuleStatus
    network_name: str | None


@dataclass(frozen=True)
class Alerts:
    items: tuple[Alert, ...]
    # An upgrade added the default alerts switched off, and nobody answered yet.
    offer: bool
    # Only a connected radio says which channel a message came through.
    messages: bool


@dataclass(frozen=True)
class NewAlert:
    radios: AlertRadios
    event: AlertEvent
    node_id: str | None = None


def check_new_alert(value: NewAlert) -> None:
    if (value.event, value.radios) not in _NAMES or (value.radios == "one") == (
        value.node_id is None
    ):
        raise RuleError("invalid_alert")


def default_kinds(protocol: str) -> tuple[AlertKind, ...]:
    """MeshCore radios report neither a battery nor a time that a rule can use."""
    return DEFAULT_KINDS if protocol == Protocol.MESHTASTIC.value else ("connection",)


def default_alert(kind: AlertKind, network_id: str, *, radio: bool = True) -> RuleDefinition:
    if kind != "connection":
        return alert_definition(NewAlert("mine", kind), network_id)
    return RuleDefinition(
        name="Your radio disconnects" if radio else "A connection is lost",
        scope=Scope(network_id),
        trigger=SourceHealthTrigger("stopped", LOST_SECONDS),
        conditions=Group("all", ()),
        actions=(NotifyAction("Disconnected", "warning"),),
        policy=_POLICY,
    )


def alert_definition(
    alert: NewAlert, network_id: str, node_name: str | None = None
) -> RuleDefinition:
    trigger, action = _EVENTS[alert.event]
    return RuleDefinition(
        name=_NAMES[alert.event, alert.radios].format(_short_name(node_name or "This radio")),
        scope=Scope(network_id),
        trigger=trigger,
        conditions=_conditions(alert),
        actions=(action,),
        policy=_POLICY,
    )


def _conditions(alert: NewAlert) -> Group:
    if alert.node_id is not None:
        node = Compare(ConditionField.NODE, "is_one_of", node_ids=(alert.node_id,))
        return Group("all", (node,))
    if alert.event == "quiet":
        # An own radio can send nothing for hours while it is connected. Another alert
        # tells when its connection is lost.
        others = Negate(_OWN)
        return Group("all", (_WATCHED, others) if alert.radios == "mine" else (others,))
    return Group("any", (_OWN, _WATCHED)) if alert.radios == "mine" else Group("all", ())


def _short_name(name: str) -> str:
    """Radios choose their names, so a name can hold what a rule name must not."""
    visible = "".join(
        char for char in name if unicodedata.category(char) not in {"Cc", "Cf", "Cs", "Zl", "Zp"}
    ).strip()
    return visible[: MAX_NAME // 2].strip() or "This radio"


def is_alert(definition: RuleDefinition) -> bool:
    return bool(definition.actions) and all(item.kind == "notify" for item in definition.actions)


def same_alert(first: RuleDefinition, second: RuleDefinition) -> bool:
    """Compare what two rules do, whatever their names are."""
    return (first.scope, first.trigger, first.conditions, first.actions) == (
        second.scope,
        second.trigger,
        second.conditions,
        second.actions,
    )


def alert_detail(definition: RuleDefinition, source_names: tuple[str, ...]) -> str | None:
    """Say when the alert comes, for the triggers that have a limit."""
    trigger = definition.trigger
    if isinstance(trigger, ThresholdTrigger) and METRICS.get(trigger.metric) == "1":
        return f"{trigger.direction.capitalize()} {round(trigger.value * 100, 1):g}%"
    if isinstance(trigger, FreshnessTrigger):
        after = _span(trigger.after_seconds)
        return f"No word for {after}" if trigger.change == "silent" else f"Back after {after}"
    if isinstance(trigger, SourceHealthTrigger) and source_names:
        more = len(source_names) - 2
        shown = source_names if more <= 0 else (*source_names[:2], f"{more} more")
        return " and ".join(shown) if len(shown) < 3 else f"{shown[0]}, {shown[1]}, and {shown[2]}"
    return None


def _span(seconds: int) -> str:
    for size, name in ((86_400, "day"), (3_600, "hour"), (60, "minute"), (1, "second")):
        # Two days are easier to read than 48 hours, and 36 hours than a part of a day.
        if seconds % size == 0 and seconds >= size * (2 if name == "day" else 1):
            count = seconds // size
            return f"{count} {name}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"
