"""The limits that every automated transmission passes before a command exists.

They are separate from the pacing of the command queue, which still applies afterward.
Budgets cover a physical radio and a whole network, because a sender or target can be
forged and a cooldown that depends on either can then be avoided.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.command_pacing import MESSAGE_INTERVAL
from bunnyui.domain.command_routing import CHANNEL_MESSAGES, Operation, require_range
from bunnyui.domain.rule_events import Budgets, SourceFacts, Transmission, World

BUDGET_WINDOW = timedelta(hours=1)
DEFAULT_BUDGETS = Budgets(source_ms=18_000, network_ms=36_000)
MIN_BUDGET_MS = 1_000
# Three and six percent of an hour. Automation is never the main user of a channel.
MAX_SOURCE_BUDGET_MS = 108_000
MAX_NETWORK_BUDGET_MS = 216_000
MAX_CHANNEL_UTILIZATION = 0.25
# A radio reports its own utilization regularly. An older value describes another hour.
UTILIZATION_LIFETIME = timedelta(hours=1)
MAX_WAITING_AUTOMATED = 10

SOURCE_INTERVALS: dict[Operation, timedelta] = {
    Operation.TRACEROUTE: timedelta(minutes=3),
    Operation.CHANNEL_TAPBACK: MESSAGE_INTERVAL,
    Operation.CHANNEL_REPLY: MESSAGE_INTERVAL,
}
TARGET_INTERVALS: dict[Operation, timedelta] = {
    Operation.TRACEROUTE: timedelta(hours=3),
    Operation.REQUEST_NEIGHBOR_INFO: timedelta(hours=4),
    # The contract sets no longer automatic limit for these. One hour prevents a rule on a
    # one-minute schedule from asking the same node again and again.
    Operation.REQUEST_NODE_INFO: timedelta(hours=1),
    Operation.REQUEST_POSITION: timedelta(hours=1),
    Operation.REQUEST_TELEMETRY: timedelta(hours=1),
}
# Every earlier send that a limit can still need.
LEDGER_PERIOD = max((*TARGET_INTERVALS.values(), *SOURCE_INTERVALS.values(), BUDGET_WINDOW))


class Skip(StrEnum):
    """Why a run or an action did not happen. The interface explains every value."""

    NO_MATCH = "no_match"
    CONDITION_UNKNOWN = "condition_unknown"
    COOLDOWN = "cooldown"
    RULE_RATE_LIMIT = "rule_rate_limit"
    MISSED_OFFLINE = "skipped_offline"
    STALE_EVENT = "stale_event"
    AUTOMATION_PAUSED = "automation_paused"
    TRANSMISSIONS_PAUSED = "transmissions_paused"
    FIXTURE_ACTIVE = "fixture_source_active"
    AUTOMATION_LOOP = "automation_loop"
    MQTT_ONLY_INPUT = "mqtt_only_input"
    NO_RADIO_HEARD = "no_radio_heard_message"
    NO_ELIGIBLE_SOURCE = "no_eligible_source"
    NO_TARGET = "no_eligible_target"
    TARGET_UNKNOWN = "target_unknown"
    TARGET_NOT_HEARD = "target_not_heard_recently"
    TARGET_CONFLICT = "target_identity_conflict"
    TARGET_IS_RADIO = "target_is_radio"
    TARGET_PROTOCOL = "meshcore_operation_unproven"
    CHANNEL_DISABLED = "radio_channel_disabled"
    HOP_LIMIT = "hop_limit_above_configured"
    HOP_LIMIT_UNKNOWN = "configured_hop_limit_unknown"
    CHANNEL_BUSY = "channel_utilization_high"
    DUTY_CYCLE = "duty_cycle_hold"
    QUEUE_LIMIT = "automation_queue_full"
    SOURCE_INTERVAL = "source_interval"
    TARGET_INTERVAL = "target_interval"
    SOURCE_BUDGET = "source_airtime_budget"
    NETWORK_BUDGET = "network_airtime_budget"


@dataclass(frozen=True)
class Refusal:
    """One limit that applies, and when it can next allow the send, if that is known."""

    reason: str
    next_at: datetime | None = None


def check_budgets(budgets: Budgets) -> None:
    require_range(budgets.source_ms, MIN_BUDGET_MS, MAX_SOURCE_BUDGET_MS, "invalid_source_budget")
    require_range(
        budgets.network_ms, MIN_BUDGET_MS, MAX_NETWORK_BUDGET_MS, "invalid_network_budget"
    )


def airtime_used(sends: Iterable[Transmission], now: datetime) -> int:
    return sum(item.airtime_ms for item in sends if item.at > now - BUDGET_WINDOW)


def _budget_refusal(
    sends: list[Transmission], budget: int, airtime_ms: int, now: datetime, reason: Skip
) -> Refusal | None:
    current = sorted(
        (item for item in sends if item.at > now - BUDGET_WINDOW), key=lambda item: item.at
    )
    used = sum(item.airtime_ms for item in current)
    if used + airtime_ms <= budget:
        return None
    # The send becomes possible when enough earlier sends have left the window.
    for item in current:
        used -= item.airtime_ms
        if used + airtime_ms <= budget:
            return Refusal(reason, item.at + BUDGET_WINDOW)
    # One packet is larger than the whole budget, so waiting never helps.
    return Refusal(reason)


def _interval_refusal(
    sends: Iterable[Transmission], interval: timedelta | None, now: datetime, reason: Skip
) -> Refusal | None:
    if interval is None:
        return None
    latest = max((item.at for item in sends), default=None)
    if latest is None or latest + interval <= now:
        return None
    return Refusal(reason, latest + interval)


def _same_kind(item: Transmission, operation: Operation) -> bool:
    # A tapback and a reply are both text packets, and share one firmware limit.
    if operation in CHANNEL_MESSAGES:
        return item.operation in CHANNEL_MESSAGES
    return item.operation is operation


def global_refusal(world: World) -> Refusal | None:
    """Return what stops every automated transmission at present."""
    if world.fixture_mode:
        return Refusal(Skip.FIXTURE_ACTIVE)
    if world.transmissions_paused:
        return Refusal(Skip.TRANSMISSIONS_PAUSED)
    return Refusal(Skip.AUTOMATION_PAUSED) if world.automation_paused else None


def radio_refusal(source: SourceFacts, now: datetime) -> Refusal | None:
    """Return what the radio itself reports. Dispatch checks the same facts again."""
    if source.channel_utilization is not None and (
        source.channel_utilization > MAX_CHANNEL_UTILIZATION
    ):
        return Refusal(Skip.CHANNEL_BUSY)
    if source.held_until is not None and source.held_until > now:
        return Refusal(Skip.DUTY_CYCLE, source.held_until)
    return None


def source_refusal(
    world: World, source: SourceFacts, operation: Operation, airtime_ms: int
) -> Refusal | None:
    """Return the first limit of a radio or network, whatever the target is."""
    found = radio_refusal(source, world.now)
    if found is not None:
        return found
    if source.waiting_automated >= MAX_WAITING_AUTOMATED:
        return Refusal(Skip.QUEUE_LIMIT)
    of_radio = [item for item in world.recent if item.physical_id == source.physical_id]
    of_network = [item for item in world.recent if item.network_id == source.network_id]
    return (
        _interval_refusal(
            (item for item in of_radio if _same_kind(item, operation)),
            SOURCE_INTERVALS.get(operation),
            world.now,
            Skip.SOURCE_INTERVAL,
        )
        or _budget_refusal(
            of_radio, world.budgets.source_ms, airtime_ms, world.now, Skip.SOURCE_BUDGET
        )
        or _budget_refusal(
            of_network, world.budgets.network_ms, airtime_ms, world.now, Skip.NETWORK_BUDGET
        )
    )


def target_refusal(
    world: World, network_id: str, target_id: str, operation: Operation
) -> Refusal | None:
    """Return the interval of one target, whichever radio asked it before."""
    return _interval_refusal(
        (
            item
            for item in world.recent
            if item.network_id == network_id
            and item.target_id == target_id
            and item.operation is operation
        ),
        TARGET_INTERVALS.get(operation),
        world.now,
        Skip.TARGET_INTERVAL,
    )
