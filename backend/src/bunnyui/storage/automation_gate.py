"""What holds back automated commands at dispatch, after a rule already queued them.

A radio can become busy, and the owner can pause automation, while a command waits. Manual
commands keep their own rules and never pass through this gate.
"""

from datetime import datetime

from bunnyui.domain.command_routing import CommandRadio, Operation
from bunnyui.domain.rule_limits import (
    MAX_CHANNEL_UTILIZATION,
    SOURCE_INTERVALS,
    UTILIZATION_LIFETIME,
)
from bunnyui.storage.command_tables import CommandRadioPacingRow
from bunnyui.storage.rule_tables import RuleRuntimeRow
from bunnyui.storage.source_tables import SourceHealthRow
from sqlalchemy.orm import Session


def recent_utilization(health: SourceHealthRow | None, now: datetime) -> float | None:
    """Return the channel utilization that a radio told its own session within the last hour.

    The node's stored measurements cannot answer this. Any sender can forge them.
    """
    payload = health.payload if health is not None else {}
    value, at = (
        payload.get("radio_channel_utilization"),
        payload.get("radio_channel_utilization_at"),
    )
    if value is None or at is None or now - datetime.fromisoformat(at) > UTILIZATION_LIFETIME:
        return None
    return float(value)


def automated_send_time(
    operation: Operation, pacing: CommandRadioPacingRow, now: datetime
) -> datetime:
    """Return when the radio's longer interval for automation permits this operation.

    A plan already applied the interval, but a hold can release several commands together.
    """
    interval, last = SOURCE_INTERVALS.get(operation), pacing.last_traceroute_at
    if operation is not Operation.TRACEROUTE or interval is None or last is None:
        return now
    return max(now, last + interval)


class AutomationGate:
    """Read the state once for one claim, and only when an automated command is due."""

    def __init__(self, session: Session, radio: CommandRadio, now: datetime) -> None:
        self._session, self._radio, self._now = session, radio, now
        self._held: bool | None = None

    def held(self) -> bool:
        if self._held is None:
            runtime = self._session.get(RuleRuntimeRow, 1)
            health = self._session.get(SourceHealthRow, self._radio.source_id)
            used = recent_utilization(health, self._now)
            self._held = (runtime is None or runtime.automation_paused) or (
                used is not None and used > MAX_CHANNEL_UTILIZATION
            )
        return self._held
