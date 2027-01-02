"""Decide what one rule does about one event. The engine and the preview share this.

Every function is pure. The engine stores the plan and submits its commands in one
transaction. The preview only shows it, so a preview cannot use other rules or limits.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Literal

from bunnyui.domain.airtime import operation_airtime_ms
from bunnyui.domain.command_routing import BROADCAST_ID, Operation
from bunnyui.domain.rule_conditions import ConditionResult, TextMatcher, evaluate
from bunnyui.domain.rule_definition import (
    DAY_SECONDS,
    SCHEDULE_KINDS,
    Action,
    ClockTrigger,
    IntervalTrigger,
    MessageTrigger,
    ReplyAction,
    RequestAction,
    RuleDefinition,
    TapbackAction,
)
from bunnyui.domain.rule_events import (
    MAX_EVENT_AGE,
    Budgets,
    NodeFacts,
    Reception,
    RuleEvent,
    SourceFacts,
    Transmission,
    World,
)
from bunnyui.domain.rule_limits import (
    SOURCE_INTERVALS,
    TARGET_INTERVALS,
    Refusal,
    Skip,
    global_refusal,
    source_refusal,
    target_refusal,
)

DAY = DAY_SECONDS


@dataclass(frozen=True)
class PlannedAction:
    """One action with its decision. `send` and `apply` happen, and `skip` has a reason."""

    index: int
    kind: str
    decision: Literal["send", "apply", "skip"]
    reason: str | None = None
    next_at: datetime | None = None
    operation: Operation | None = None
    source_id: str | None = None
    source_name: str | None = None
    physical_id: str | None = None
    target_id: str | None = None
    target_name: str | None = None
    target_native_id: str | None = None
    channel_index: int | None = None
    airtime_ms: int = 0


@dataclass(frozen=True)
class RunPlan:
    outcome: Literal["acted", "skipped", "no_match"]
    reason: str | None = None
    next_at: datetime | None = None
    conditions: tuple[ConditionResult, ...] = ()
    actions: tuple[PlannedAction, ...] = ()
    # The cooldown that this run starts.
    cooldown_key: str | None = None
    cooldown_until: datetime | None = None


def relevant_event(definition: RuleDefinition, event: RuleEvent) -> RuleEvent | None:
    """Return the part of an event that this rule covers, or None if it covers nothing.

    A rule sees a message only through the receptions of its own sources and channels.
    """
    trigger, scope = definition.trigger, definition.scope
    if event.kind != trigger.kind or event.network_id != scope.network_id:
        return None
    if isinstance(trigger, MessageTrigger):
        if event.message is None:
            return None
        receptions = tuple(
            item
            for item in event.message.receptions
            if item.channel_index in trigger.channels
            and (not scope.source_ids or item.source_id in scope.source_ids)
        )
        if not receptions:
            return None
        return replace(
            event,
            message=replace(event.message, receptions=receptions),
            mqtt_only=all(item.via_mqtt for item in receptions),
        )
    if event.source_id is not None and scope.source_ids:
        return event if event.source_id in scope.source_ids else None
    return event


def cooldown_key(definition: RuleDefinition, event: RuleEvent) -> str:
    if definition.policy.cooldown_scope == "node" and event.node_id is not None:
        return f"node:{event.node_id}"
    return "rule"


def _scoped_sources(definition: RuleDefinition, world: World) -> list[SourceFacts]:
    """List the radios of the rule, in the owner's order, or with the least used first."""
    scope = definition.scope
    sources = [item for item in world.sources if item.network_id == scope.network_id]
    if scope.source_ids:
        order = {id: index for index, id in enumerate(scope.source_ids)}
        return sorted(
            (item for item in sources if item.id in order), key=lambda item: order[item.id]
        )
    used: dict[str, int] = {}
    for item in world.recent:
        used[item.physical_id] = used.get(item.physical_id, 0) + item.airtime_ms
    return sorted(sources, key=lambda item: (used.get(item.physical_id, 0), item.id))


def _soonest(refusals: list[Refusal]) -> Refusal:
    """Prefer the refusal that ends first, because it decides when anything can happen."""
    timed = [item for item in refusals if item.next_at is not None]
    if timed:
        return min(timed, key=lambda item: item.next_at or _NEVER)
    return refusals[0]


def _radio_problem(
    source: SourceFacts, channel: int, hop_limit: int | None, *, mqtt_only: bool
) -> Refusal | None:
    if source.reason is not None:
        return Refusal(source.reason)
    if mqtt_only and source.mqtt_reason is not None:
        return Refusal(source.mqtt_reason)
    if channel not in (source.mqtt_channels if mqtt_only else source.channels):
        return Refusal(Skip.CHANNEL_DISABLED)
    if source.hop_limit is None:
        return Refusal(Skip.HOP_LIMIT_UNKNOWN)
    if hop_limit is not None and hop_limit > source.hop_limit:
        return Refusal(Skip.HOP_LIMIT)
    return None


def _target_problem(action: RequestAction, node: NodeFacts | None, world: World) -> Refusal | None:
    if node is None:
        return Refusal(Skip.TARGET_UNKNOWN)
    if node.protocol != "meshtastic":
        return Refusal(Skip.TARGET_PROTOCOL)
    if node.conflicted:
        return Refusal(Skip.TARGET_CONFLICT)
    if any(item.physical_id == node.native_id for item in world.sources):
        return Refusal(Skip.TARGET_IS_RADIO)
    period = timedelta(seconds=action.target.heard_within_seconds)
    if node.last_heard_at is None or world.now - node.last_heard_at > period:
        return Refusal(Skip.TARGET_NOT_HEARD)
    return target_refusal(world, node.network_id, node.native_id, action.operation)


def _plan_request(
    definition: RuleDefinition, index: int, action: RequestAction, node_id: str, world: World
) -> PlannedAction:
    node = world.nodes.get(node_id)
    base = PlannedAction(
        index,
        action.kind,
        "skip",
        operation=action.operation,
        target_id=node_id,
        target_name=node.name if node is not None else None,
        target_native_id=node.native_id if node is not None else None,
        channel_index=action.channel_index,
    )
    problem = _target_problem(action, node, world)
    if problem is not None or node is None:
        found = problem or Refusal(Skip.TARGET_UNKNOWN)
        return replace(base, reason=str(found.reason), next_at=found.next_at)
    refusals: list[Refusal] = []
    for source in _scoped_sources(definition, world):
        airtime = operation_airtime_ms(action.operation, source.modem_preset)
        refusal = _radio_problem(
            source, action.channel_index, action.hop_limit, mqtt_only=node.mqtt_only
        ) or source_refusal(world, source, action.operation, airtime)
        if refusal is None:
            return replace(
                base,
                decision="send",
                source_id=source.id,
                source_name=source.name,
                physical_id=source.physical_id,
                airtime_ms=airtime,
            )
        refusals.append(refusal)
    found = _soonest(refusals) if refusals else Refusal(Skip.NO_ELIGIBLE_SOURCE)
    return replace(base, reason=str(found.reason), next_at=found.next_at)


def record_send(world: World, action: PlannedAction) -> World:
    """Count a planned send, so that the next decision in the same run sees it."""
    if (
        action.decision != "send"
        or action.operation is None
        or action.physical_id is None
        or action.target_native_id is None
    ):
        return world
    source = next(item for item in world.sources if item.id == action.source_id)
    sent = Transmission(
        action.operation,
        action.physical_id,
        source.network_id,
        action.target_native_id,
        world.now,
        action.airtime_ms,
    )
    return replace(
        world,
        recent=(*world.recent, sent),
        sources=tuple(
            replace(item, waiting_automated=item.waiting_automated + 1)
            if item.id == source.id
            else item
            for item in world.sources
        ),
    )


# These reasons belong to one target. Another target can still be possible.
_NEVER = datetime.max.replace(tzinfo=UTC)
_TARGET_REASONS = frozenset(
    {
        Skip.TARGET_UNKNOWN,
        Skip.TARGET_NOT_HEARD,
        Skip.TARGET_CONFLICT,
        Skip.TARGET_IS_RADIO,
        Skip.TARGET_PROTOCOL,
        Skip.TARGET_INTERVAL,
    }
)


def _plan_requests(
    definition: RuleDefinition, index: int, action: RequestAction, event: RuleEvent, world: World
) -> Iterator[PlannedAction]:
    """Ask targets until the limit of the rule, and explain why fewer were asked."""
    if action.target.select == "trigger_node":
        targets = (event.node_id,) if event.node_id is not None else ()
    else:
        targets = world.candidates.get(index, ())
    wanted = min(definition.policy.max_targets, max(len(targets), 1))
    sent = 0
    skipped: list[PlannedAction] = []
    for node_id in targets:
        if sent >= wanted:
            return
        planned = _plan_request(definition, index, action, node_id, world)
        if planned.decision == "send":
            sent += 1
            world = record_send(world, planned)
            yield planned
            continue
        skipped.append(planned)
        if planned.reason not in _TARGET_REASONS and not (
            world.nodes[node_id].mqtt_only if node_id in world.nodes else False
        ):
            # A limit of the radios or the network stops every remaining target too.
            yield planned
            return
    if sent >= wanted:
        return
    if not skipped:
        yield PlannedAction(
            index, action.kind, "skip", Skip.NO_TARGET.value, operation=action.operation
        )
        return
    timed = [item for item in skipped if item.next_at is not None]
    yield min(timed, key=lambda item: item.next_at or _NEVER) if timed else skipped[0]


def _responders(definition: RuleDefinition, receptions: tuple[Reception, ...]) -> list[Reception]:
    """Order the radios that hold the message. The order does not depend on arrival."""
    order = {id: index for index, id in enumerate(definition.scope.source_ids)}
    return sorted(
        (item for item in receptions if not item.via_mqtt or definition.policy.allow_mqtt_input),
        key=lambda item: (
            item.via_mqtt,
            order.get(item.source_id, len(order)),
            -(item.snr_db if item.snr_db is not None else -1000.0),
            item.source_id,
        ),
    )


def _plan_message(
    definition: RuleDefinition,
    index: int,
    action: TapbackAction | ReplyAction,
    event: RuleEvent,
    world: World,
) -> Iterator[PlannedAction]:
    tapback = isinstance(action, TapbackAction)
    operation = Operation.CHANNEL_TAPBACK if tapback else Operation.CHANNEL_REPLY
    size = len((action.emoji if tapback else action.text).encode())
    node = world.nodes.get(event.node_id or "")
    base = PlannedAction(
        index,
        action.kind,
        "skip",
        operation=operation,
        target_id=event.node_id,
        target_name=node.name if node is not None else None,
        target_native_id=BROADCAST_ID,
    )
    if node is not None and node.conflicted:
        yield replace(base, reason=Skip.TARGET_CONFLICT.value)
        return
    receptions = event.message.receptions if event.message is not None else ()
    sources = {item.id: item for item in world.sources}
    refusals: list[Refusal] = []
    sent = 0
    for reception in _responders(definition, receptions):
        source = sources.get(reception.source_id)
        if source is None:
            continue
        airtime = operation_airtime_ms(operation, source.modem_preset, size)
        refusal = _radio_problem(
            source, reception.channel_index, None, mqtt_only=False
        ) or source_refusal(world, source, operation, airtime)
        if refusal is not None:
            refusals.append(refusal)
            continue
        planned = replace(
            base,
            decision="send",
            source_id=source.id,
            source_name=source.name,
            physical_id=source.physical_id,
            channel_index=reception.channel_index,
            airtime_ms=airtime,
        )
        world = record_send(world, planned)
        yield planned
        sent += 1
        if sent >= definition.policy.max_responders:
            return
    if not sent:
        found = _soonest(refusals) if refusals else Refusal(Skip.NO_RADIO_HEARD)
        yield replace(base, reason=str(found.reason), next_at=found.next_at)


def _transmission_refusal(
    definition: RuleDefinition, event: RuleEvent, world: World
) -> Refusal | None:
    if event.automated:
        # A result of a rule must not start another transmission, or two rules could
        # answer each other for ever.
        return Refusal(Skip.AUTOMATION_LOOP)
    if event.mqtt_only and not definition.policy.allow_mqtt_input:
        return Refusal(Skip.MQTT_ONLY_INPUT)
    return global_refusal(world)


def _plan_action(
    definition: RuleDefinition, index: int, action: Action, event: RuleEvent, world: World
) -> tuple[PlannedAction, ...]:
    if action.kind == "notify" or action.kind == "watch":
        node = world.nodes.get(event.node_id or "")
        if action.kind == "watch" and node is None:
            return (PlannedAction(index, action.kind, "skip", Skip.TARGET_UNKNOWN.value),)
        return (
            PlannedAction(
                index,
                action.kind,
                "apply",
                target_id=event.node_id,
                target_name=node.name if node is not None else None,
                target_native_id=node.native_id if node is not None else None,
            ),
        )
    stopped = _transmission_refusal(definition, event, world)
    if stopped is not None:
        operation = action.operation if isinstance(action, RequestAction) else None
        return (
            PlannedAction(index, action.kind, "skip", str(stopped.reason), operation=operation),
        )
    if isinstance(action, RequestAction):
        return tuple(_plan_requests(definition, index, action, event, world))
    return tuple(_plan_message(definition, index, action, event, world))


def plan_run(
    definition: RuleDefinition, event: RuleEvent, world: World, matches: TextMatcher
) -> RunPlan | None:
    """Evaluate one event. None means that the event is outside the rule's scope."""
    relevant = relevant_event(definition, event)
    if relevant is None:
        return None
    if relevant.kind not in SCHEDULE_KINDS and world.now - relevant.occurred_at > MAX_EVENT_AGE:
        return RunPlan("skipped", Skip.STALE_EVENT.value)
    node = world.nodes.get(relevant.node_id or "")
    result, trace = evaluate(definition.conditions, relevant, node, world.now, matches)
    if result is not True:
        reason = Skip.NO_MATCH if result is False else Skip.CONDITION_UNKNOWN
        return RunPlan("no_match", reason.value, conditions=trace)
    key = cooldown_key(definition, relevant)
    until = world.cooldowns.get(key)
    if until is not None and until > world.now:
        return RunPlan("skipped", Skip.COOLDOWN.value, until, trace)
    window = definition.policy.rate_limit_window
    if window is not None:
        cutoff = world.now - window
        counted = sorted((at for at in world.acted_at if at > cutoff), reverse=True)
        if len(counted) >= definition.policy.max_runs:
            next_at = counted[definition.policy.max_runs - 1] + window
            return RunPlan("skipped", Skip.RULE_RATE_LIMIT.value, next_at, trace)
    actions: list[PlannedAction] = []
    for index, action in enumerate(definition.actions):
        for planned in _plan_action(definition, index, action, relevant, world):
            actions.append(planned)
            world = record_send(world, planned)
    acted = any(item.decision != "skip" for item in actions)
    if not acted:
        skipped = [item for item in actions if item.reason is not None]
        found = _soonest([Refusal(item.reason or "", item.next_at) for item in skipped])
        return RunPlan("skipped", found.reason, found.next_at, trace, tuple(actions))
    period = definition.policy.cooldown_seconds
    return RunPlan(
        "acted",
        conditions=trace,
        actions=tuple(actions),
        cooldown_key=key if period else None,
        cooldown_until=world.now + timedelta(seconds=period) if period else None,
    )


def plan_retry(
    definition: RuleDefinition, index: int, node_id: str, world: World
) -> PlannedAction | None:
    """Check a second request as strictly as the first. None means that it cannot repeat."""
    action = definition.actions[index] if index < len(definition.actions) else None
    if not isinstance(action, RequestAction):
        return None
    stopped = global_refusal(world)
    if stopped is not None:
        return PlannedAction(
            index,
            action.kind,
            "skip",
            str(stopped.reason),
            operation=action.operation,
            target_id=node_id,
        )
    return _plan_request(definition, index, action, node_id, world)


@dataclass(frozen=True)
class DailyEstimate:
    """The most that a rule can send in a day, after every limit. It is not a forecast."""

    sends: int
    airtime_ms: int
    daily_budget_ms: int
    # The limit that sets the number.
    limited_by: Literal["schedule", "cooldown", "rate_limit", "interval", "budget", "none"]


def _runs_per_day(definition: RuleDefinition) -> tuple[float | None, str]:
    trigger, policy = definition.trigger, definition.policy
    runs, reason = None, "cooldown"
    if isinstance(trigger, IntervalTrigger):
        runs, reason = DAY / max(trigger.every_seconds, 1), "schedule"
    elif isinstance(trigger, ClockTrigger):
        runs, reason = 1.0, "schedule"
    if policy.cooldown_seconds and policy.cooldown_scope == "rule":
        by_cooldown = DAY / policy.cooldown_seconds
        if runs is None or by_cooldown < runs:
            runs, reason = by_cooldown, "cooldown"
    window = policy.rate_limit_window
    if window is not None:
        by_rate = policy.max_runs * DAY / window.total_seconds()
        if runs is None or by_rate < runs:
            return by_rate, "rate_limit"
    return runs, reason


def estimate_daily(
    definition: RuleDefinition, budgets: Budgets, presets: tuple[str | None, ...]
) -> DailyEstimate:
    """Bound the sends and airtime in a day for the radios that this rule can use."""
    if not definition.transmits:
        return DailyEstimate(0, 0, 0, "none")
    runs, run_limit = _runs_per_day(definition)
    radios = max(len(presets), 1)
    daily_budget = min(budgets.network_ms, budgets.source_ms * radios) * 24
    sends, airtime, limit = 0.0, 0.0, run_limit
    rate_limited = False
    for action in definition.actions:
        if isinstance(action, RequestAction):
            operation, size, times = action.operation, 0, definition.policy.max_targets
        elif isinstance(action, TapbackAction):
            operation, size = Operation.CHANNEL_TAPBACK, len(action.emoji.encode())
            times = definition.policy.max_responders
        elif isinstance(action, ReplyAction):
            operation, size = Operation.CHANNEL_REPLY, len(action.text.encode())
            times = definition.policy.max_responders
        else:
            continue
        # The fastest radio permits the most sends within one budget.
        cost = min(operation_airtime_ms(operation, item, size) for item in presets or (None,))
        possible = daily_budget / cost
        bound = "budget"
        interval = SOURCE_INTERVALS.get(operation)
        if interval is not None and DAY / interval.total_seconds() * radios < possible:
            possible, bound = DAY / interval.total_seconds() * radios, "interval"
        target_interval = TARGET_INTERVALS.get(operation)
        fixed = isinstance(action, RequestAction) and action.target.select == "nodes"
        if target_interval is not None and fixed and isinstance(action, RequestAction):
            by_target = DAY / target_interval.total_seconds() * len(action.target.node_ids)
            if by_target < possible:
                possible, bound = by_target, "interval"
        planned = None if runs is None else runs * times * definition.policy.max_attempts
        if planned is not None and planned <= possible:
            possible, bound = planned, run_limit
        rate_limited |= bound == "rate_limit"
        sends += possible
        airtime += possible * cost
        limit = bound
    if airtime > daily_budget:
        sends, airtime, limit = sends * daily_budget / airtime, float(daily_budget), "budget"
    elif rate_limited:
        limit = "rate_limit"
    whole = -int(-sends // 1)
    match limit:
        case "schedule" | "cooldown" | "rate_limit" | "interval" | "budget":
            return DailyEstimate(whole, int(airtime), daily_budget, limit)
        case _:
            return DailyEstimate(whole, int(airtime), daily_budget, "none")
