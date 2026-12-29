"""Starting points for common rules. Each one is an ordinary definition without a network."""

from dataclasses import dataclass, replace

from bunnyui.domain.command_routing import Operation
from bunnyui.domain.rule_definition import (
    DAY_SECONDS,
    HOUR_SECONDS,
    Action,
    ClockTrigger,
    Compare,
    ConditionField,
    FreshnessTrigger,
    Group,
    IntervalTrigger,
    MessageTrigger,
    NeighborTrigger,
    NodeHeardTrigger,
    NotifyAction,
    Policy,
    RequestAction,
    RuleDefinition,
    Scope,
    SourceHealthTrigger,
    TapbackAction,
    Target,
    ThresholdTrigger,
    Trigger,
)


@dataclass(frozen=True)
class RuleTemplate:
    id: str
    name: str
    summary: str
    definition: RuleDefinition


def _template(
    id: str,
    name: str,
    summary: str,
    trigger: Trigger,
    action: Action,
    *conditions: Compare,
    policy: Policy | None = None,
) -> RuleTemplate:
    definition = RuleDefinition(
        name=name,
        scope=Scope(""),
        trigger=trigger,
        conditions=Group("all", conditions),
        actions=(action,),
        policy=policy or Policy(),
    )
    return RuleTemplate(id, name, summary, definition)


_EVERY_NODE = Policy(cooldown_seconds=6 * HOUR_SECONDS, cooldown_scope="node", max_runs=6)
TEMPLATES: tuple[RuleTemplate, ...] = (
    _template(
        "test-tapback",
        "React to test and ping messages",
        "Send a thumbs up when a channel message starts with test or ping, once a minute at most.",
        MessageTrigger((0,)),
        TapbackAction("👍"),
        Compare(ConditionField.MESSAGE_TEXT, "matches", text=r"(?i)^\s*(test|ping)\b"),
        policy=Policy(cooldown_seconds=60, max_runs=6, max_runs_window_seconds=HOUR_SECONDS),
    ),
    _template(
        "watched-traceroute",
        "Trace routes to watched radios",
        "Ask one watched radio for its route every 30 minutes, in turn.",
        IntervalTrigger(HOUR_SECONDS // 2),
        RequestAction(
            Operation.TRACEROUTE, Target("watched", heard_within_seconds=7 * DAY_SECONDS)
        ),
    ),
    _template(
        "returned-traceroute",
        "Trace a radio that is heard again",
        "Ask for the route of a radio that is heard again after a day.",
        FreshnessTrigger("returned", DAY_SECONDS),
        RequestAction(Operation.TRACEROUTE, Target("trigger_node")),
        policy=_EVERY_NODE,
    ),
    _template(
        "neighbor-traceroute",
        "Trace a radio with a new neighbor",
        "Ask for the route of a radio that reports a neighbor for the first time.",
        NeighborTrigger(),
        RequestAction(Operation.TRACEROUTE, Target("trigger_node")),
        policy=_EVERY_NODE,
    ),
    _template(
        "watched-telemetry",
        "Collect readings from watched radios",
        "Ask one watched radio for its battery and other readings every hour, in turn.",
        IntervalTrigger(HOUR_SECONDS),
        RequestAction(
            Operation.REQUEST_TELEMETRY, Target("watched", heard_within_seconds=DAY_SECONDS)
        ),
    ),
    _template(
        "neighbor-discovery",
        "Discover neighbors every night",
        "Ask three recently heard radios for their neighbors at 03:00.",
        ClockTrigger("03:00", "UTC", tuple(range(7))),
        RequestAction(
            Operation.REQUEST_NEIGHBOR_INFO, Target("heard", heard_within_seconds=DAY_SECONDS)
        ),
        policy=Policy(max_targets=3),
    ),
    _template(
        "new-node-details",
        "Ask a new radio for its details",
        "Request the name and hardware of a radio that is heard for the first time.",
        NodeHeardTrigger(),
        RequestAction(Operation.REQUEST_NODE_INFO, Target("trigger_node")),
        policy=Policy(cooldown_seconds=60, max_runs=12),
    ),
    _template(
        "silent-node",
        "Tell me when a watched radio goes quiet",
        "Show a notice when a watched radio was not heard for 24 hours.",
        FreshnessTrigger("silent", DAY_SECONDS),
        NotifyAction("A watched radio went quiet", "warning"),
        Compare(ConditionField.NODE_WATCHED, "is", flag=True),
    ),
    _template(
        "low-battery",
        "Tell me when a battery is low",
        "Show a notice when any radio reports less than 20% battery.",
        ThresholdTrigger("battery_level", "below", 0.2, 0.3),
        NotifyAction("A radio has a low battery", "warning"),
    ),
    _template(
        "source-stopped",
        "Tell me when a connection stops",
        "Show a notice when a connection did not work for 10 minutes.",
        SourceHealthTrigger("stopped", 600),
        NotifyAction("A connection stopped", "critical"),
    ),
)


def for_network(template: RuleTemplate, network_id: str) -> RuleDefinition:
    return replace(template.definition, scope=Scope(network_id))
