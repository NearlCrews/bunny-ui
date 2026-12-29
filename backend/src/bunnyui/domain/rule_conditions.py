"""Evaluate a condition tree with three results: true, false, and unknown.

A missing or old measurement is unknown. Unknown never becomes true, not even under
`not`, so a rule cannot act because a fact is absent.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from bunnyui.domain.rule_definition import (
    Compare,
    Condition,
    ConditionField,
    Group,
    Negate,
    local_time,
    time_zone,
)
from bunnyui.domain.rule_events import NodeFacts, Reception, RuleEvent

type TextMatcher = Callable[[str, str], bool]


@dataclass(frozen=True)
class ConditionResult:
    """The result of one comparison, for a preview and for run history. It holds no text."""

    path: str
    field: str
    result: bool | None


def best_reception(receptions: tuple[Reception, ...]) -> Reception | None:
    """Prefer a copy that came over RF, then the strongest signal, then the source ID."""
    return min(
        receptions,
        key=lambda item: (
            item.via_mqtt,
            -(item.snr_db if item.snr_db is not None else -1000.0),
            item.source_id,
        ),
        default=None,
    )


def in_local_range(now: datetime, start: str, end: str, timezone: str) -> bool:
    """Check a local time of day. The start is included, and the end is not."""
    local = now.astimezone(time_zone(timezone))
    minute = local.hour * 60 + local.minute
    first, last = (hour * 60 + part for hour, part in (local_time(start), local_time(end)))
    return first <= minute < last if first < last else minute >= first or minute < last


def _number(item: Compare, event: RuleEvent, node: NodeFacts | None, now: datetime) -> float | None:
    if item.field is ConditionField.METRIC:
        sample = node.metrics.get(item.metric or "") if node is not None else None
        if sample is None or sample.received_at is None or item.max_age_seconds is None:
            return None
        age = now - sample.received_at
        return sample.value if age <= timedelta(seconds=item.max_age_seconds) else None
    if item.field is ConditionField.LAST_HEARD_SECONDS:
        heard = node.last_heard_at if node is not None else None
        return max(0.0, (now - heard).total_seconds()) if heard is not None else None
    reception = best_reception(event.message.receptions) if event.message is not None else None
    if reception is None:
        return None
    if item.field is ConditionField.HOPS_AWAY:
        return reception.hops_away
    return reception.snr_db if item.field is ConditionField.SNR_DB else reception.rssi_dbm


def _compare_number(value: float | None, operator: str, limit: float | None) -> bool | None:
    if value is None or limit is None:
        return None
    match operator:
        case "less_than":
            return value < limit
        case "at_most":
            return value <= limit
        case "at_least":
            return value >= limit
        case "greater_than":
            return value > limit
        case _:
            return None


def _compare(
    item: Compare,
    event: RuleEvent,
    node: NodeFacts | None,
    now: datetime,
    matches: TextMatcher,
) -> bool | None:
    match item.field:
        case ConditionField.MESSAGE_TEXT:
            if event.message is None or event.message.text is None or not item.text:
                return None
            return matches(item.text, event.message.text)
        case ConditionField.NODE:
            return event.node_id in item.node_ids if event.node_id is not None else None
        case ConditionField.NODE_WATCHED:
            return node.watched is item.flag if node is not None else None
        case ConditionField.NODE_OWN:
            return node.own is item.flag if node is not None else None
        case ConditionField.VIA_MQTT:
            if event.message is None or not event.message.receptions:
                return None
            # The message came over RF if any source heard it over RF.
            return all(value.via_mqtt for value in event.message.receptions) is item.flag
        case ConditionField.LOCAL_TIME:
            if item.start is None or item.end is None or item.timezone is None:
                return None
            return in_local_range(now, item.start, item.end, item.timezone)
        case _:
            return _compare_number(_number(item, event, node, now), item.operator, item.number)


def evaluate(
    condition: Condition,
    event: RuleEvent,
    node: NodeFacts | None,
    now: datetime,
    matches: TextMatcher,
) -> tuple[bool | None, tuple[ConditionResult, ...]]:
    """Return the result of the tree, and of every comparison in it."""
    trace: list[ConditionResult] = []

    def visit(item: Condition, path: str) -> bool | None:
        if isinstance(item, Compare):
            result = _compare(item, event, node, now, matches)
            trace.append(ConditionResult(path, item.field.value, result))
            return result
        if isinstance(item, Negate):
            inner = visit(item.item, f"{path}.item")
            return None if inner is None else not inner
        return _combine(
            item, [visit(child, f"{path}.items.{index}") for index, child in enumerate(item.items)]
        )

    return visit(condition, "conditions"), tuple(trace)


def _combine(group: Group, results: list[bool | None]) -> bool | None:
    if not results:
        return True
    decisive = group.match == "any"
    if decisive in results:
        return decisive
    return None if None in results else not decisive
