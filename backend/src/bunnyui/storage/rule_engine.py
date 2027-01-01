"""One bounded step of the only rule engine, on the connection that owns the projector role.

A step takes its locks in this order: the engine's state, every enabled rule by ID, and then
the locks of the command queue. The rule API takes the first two in the same order. A step
that cannot get a lock changes nothing, and the next step does the work again.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from functools import partial
from typing import Any, cast

from bunnyui.domain.observations import utc_now
from bunnyui.domain.rule_conditions import TextMatcher
from bunnyui.domain.rule_definition import ClockTrigger, IntervalTrigger, RuleDefinition, RuleError
from bunnyui.domain.rule_events import (
    RESPONDER_WINDOW,
    MessageFacts,
    Reception,
    RuleEvent,
)
from bunnyui.domain.rule_limits import Skip
from bunnyui.domain.rule_schedule import (
    LATE_LIMIT,
    check_due,
    clock_stepped_back,
    next_occurrence,
)
from bunnyui.domain.sources import SourceError, mesh_node_id, node_number
from bunnyui.storage import rule_signals
from bunnyui.storage.command_codec import decode_command
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.command_transactions import ACTIVE_COMMANDS
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.rule_notices import announce, close_notice, raise_notice
from bunnyui.storage.rule_runs import RuleRunner, active_definition
from bunnyui.storage.rule_signals import (
    finish_signal,
    live_input,
    pending_signals,
    reception_entries,
    reception_text,
)
from bunnyui.storage.rule_subjects import SUBJECT_KINDS, watch_subjects
from bunnyui.storage.rule_tables import (
    RuleAttemptRow,
    RuleMessageInputRow,
    RuleRow,
    RuleRuntimeRow,
    RuleSignalRow,
)
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

MAX_SIGNALS = 20
MAX_OUTCOMES = 50
MAX_RETRIES = 20
SUBJECT_INTERVAL = timedelta(seconds=10)
# A longer pause than this between two steps means that the engine was not watching.
RESUME_GAP = timedelta(seconds=90)
CLOCK_NOTICE = "clock"
SIGNALS_NOTICE = "signals"


class RuleEngine:
    def __init__(self, matches: TextMatcher, clock: Callable[[], datetime] = utc_now) -> None:
        self._matches, self._clock = matches, clock
        self._subjects_at: datetime | None = None
        self._dropped: int | None = None

    def step(self, session: Session) -> bool:
        """Evaluate what is due, and report whether more input already waits."""
        runtime = session.scalar(
            select(RuleRuntimeRow).where(RuleRuntimeRow.id == 1).with_for_update()
        )
        state = session.scalar(
            select(RuntimeState).where(RuntimeState.id == 1).with_for_update(read=True)
        )
        if runtime is None or state is None:
            raise RuntimeError("the rule engine state is missing")
        now = self._clock()
        if self._dropped is None:
            self._dropped = _reported_losses(session, runtime)
        rules = {
            row.id: row
            for row in session.scalars(
                select(RuleRow)
                .where(RuleRow.status == "enabled")
                .order_by(RuleRow.id)
                .with_for_update()
            )
        }
        runner = RuleRunner(session, state, self._matches, self._clock)
        ordered = self._ordered(session, rules, runner)
        if runtime.epoch != state.epoch:
            if runtime.epoch is not None:
                self._restored(session, ordered, now)
            runtime.epoch = state.epoch
            runtime.seen_at = runtime.clock_paused_at = runtime.ticked_at = None
            close_notice(session, CLOCK_NOTICE, now)
        resumed = runtime.ticked_at is None or now - runtime.ticked_at > RESUME_GAP
        clock_valid = self._check_clock(session, runtime, ordered, now)
        if clock_valid:
            self._run_schedules(ordered, runner, now)
        more = self._run_signals(session, ordered, runner, now)
        seen = self._run_outcomes(session, rules, ordered, runner)
        if clock_valid:
            if (
                resumed
                or self._subjects_at is None
                or not (timedelta(0) <= now - self._subjects_at < SUBJECT_INTERVAL)
            ):
                self._watch(session, ordered, runner, now, resumed=resumed)
                self._subjects_at = now
            self._run_retries(session, rules, runner, now)
            runtime.ticked_at = now
        self._report_losses(session, runtime, now)
        if seen:
            # Last, because the command queue locks a radio before its commands.
            session.execute(
                update(CommandRow).where(CommandRow.id.in_(seen)).values(outcome_seen=True)
            )
        if runner.changed:
            announce(session)
        return more

    def _ordered(
        self, session: Session, rules: dict[str, RuleRow], runner: RuleRunner
    ) -> list[tuple[RuleRow, RuleDefinition]]:
        """Put rules with a higher priority first, because they share one airtime budget."""
        result: list[tuple[RuleRow, RuleDefinition]] = []
        for rule in rules.values():
            try:
                result.append((rule, active_definition(session, rule)))
            except RuleError, RuntimeError:
                key = f"unreadable:{rule.id}:{rule.active_version}"
                now = self._clock()
                runner.unreadable(rule, RuleEvent("unreadable", key, rule.network_id or "", now))
        return sorted(result, key=lambda item: (-item[1].policy.priority, item[0].id))

    def _restored(
        self, session: Session, rules: list[tuple[RuleRow, RuleDefinition]], now: datetime
    ) -> None:
        """Forget what waited when the backup was made. It may have happened already."""
        session.execute(delete(RuleSignalRow).where(RuleSignalRow.processed_at.is_(None)))
        session.execute(delete(RuleMessageInputRow))
        session.execute(
            update(RuleAttemptRow).where(RuleAttemptRow.retry_at.is_not(None)).values(retry_at=None)
        )
        restart_schedules(rules, now)

    def _check_clock(
        self,
        session: Session,
        runtime: RuleRuntimeRow,
        rules: list[tuple[RuleRow, RuleDefinition]],
        now: datetime,
    ) -> bool:
        if clock_stepped_back(now, runtime.seen_at):
            if runtime.clock_paused_at is None:
                runtime.clock_paused_at = now
                raise_notice(
                    session,
                    now,
                    key=CLOCK_NOTICE,
                    kind="clock",
                    severity="warning",
                    title="Schedules are paused because the system clock moved back",
                )
                announce(session)
            return False
        if runtime.clock_paused_at is not None:
            # The clock passed the latest known time again. Skip what fell due meanwhile.
            runtime.clock_paused_at = None
            close_notice(session, CLOCK_NOTICE, now)
            for rule, definition in rules:
                trigger = definition.trigger
                if (
                    isinstance(trigger, IntervalTrigger | ClockTrigger)
                    and rule.next_run_at is not None
                    and rule.next_run_at <= now
                ):
                    rule.next_run_at = next_occurrence(trigger, now, previous=rule.next_run_at)
            announce(session)
        runtime.seen_at = max(now, runtime.seen_at) if runtime.seen_at is not None else now
        return True

    def _run_schedules(
        self, rules: list[tuple[RuleRow, RuleDefinition]], runner: RuleRunner, now: datetime
    ) -> None:
        for rule, definition in rules:
            trigger = definition.trigger
            if not isinstance(trigger, IntervalTrigger | ClockTrigger):
                continue
            if rule.next_run_at is None:
                rule.next_run_at = next_occurrence(trigger, now, previous=None)
                continue
            scheduled = rule.next_run_at
            due = check_due(trigger, scheduled, now)
            if due is None:
                continue
            # The cursor moves in the same transaction as the run, so neither can repeat.
            rule.next_run_at = due.next_at
            event = RuleEvent(
                trigger.kind,
                f"{trigger.kind}:{scheduled.isoformat()}",
                definition.scope.network_id,
                scheduled,
                details={"scheduled_at": scheduled.isoformat()},
            )
            if due.missed:
                runner.skip(rule, event, Skip.MISSED_OFFLINE.value)
            else:
                runner.evaluate(rule, event)

    def _run_signals(
        self,
        session: Session,
        rules: list[tuple[RuleRow, RuleDefinition]],
        runner: RuleRunner,
        now: datetime,
    ) -> bool:
        signals = session.scalars(
            select(RuleSignalRow)
            .where(
                RuleSignalRow.processed_at.is_(None),
                # Other sources can still hear a message, so its responder is chosen later.
                or_(
                    RuleSignalRow.kind != "message",
                    RuleSignalRow.recorded_at <= now - RESPONDER_WINDOW,
                    # A record from before the clock moved back must not wait for that time.
                    RuleSignalRow.recorded_at > now + RESPONDER_WINDOW,
                ),
            )
            .order_by(RuleSignalRow.recorded_at, RuleSignalRow.key)
            .limit(MAX_SIGNALS)
        ).all()
        for signal in signals:
            try:
                event = _signal_event(session, signal)
            except AttributeError, KeyError, TypeError, ValueError:
                raise_notice(
                    session,
                    now,
                    key="automation:stored-input-invalid",
                    kind="signals",
                    severity="warning",
                    title="A stored rule input could not be read",
                )
                runner.changed = True
                event = None
            if event is not None:
                for rule, definition in rules:
                    if definition.trigger.kind == signal.kind:
                        runner.evaluate(rule, event)
            finish_signal(session, signal, now)
        return len(signals) == MAX_SIGNALS

    def _run_outcomes(
        self,
        session: Session,
        rules: dict[str, RuleRow],
        ordered: list[tuple[RuleRow, RuleDefinition]],
        runner: RuleRunner,
    ) -> list[str]:
        """Handle each finished command once, whoever asked for it."""
        rows = session.scalars(
            select(CommandRow)
            .where(~CommandRow.outcome_seen, ~ACTIVE_COMMANDS)
            .order_by(CommandRow.sequence)
            .limit(MAX_OUTCOMES)
        ).all()
        for row in rows:
            command = _guarded(lambda row=row: decode_command(row))
            if command is None:
                continue
            attempt = session.scalar(
                select(RuleAttemptRow).where(RuleAttemptRow.command_id == row.id)
            )
            if attempt is not None:
                rule = rules.get(attempt.rule_id)
                _guarded(lambda rule=rule, a=attempt, c=command: runner.settle(rule, a, c))
            if command.request.target.broadcast:
                continue
            event = RuleEvent(
                "command_outcome",
                f"command:{row.id}",
                row.network_id,
                row.changed_at,
                node_id=_guarded(
                    lambda row=row: mesh_node_id(row.network_id, node_number(row.target_id))
                ),
                source_id=row.source_id,
                automated=row.rule_id is not None,
                details={
                    "command_id": row.id,
                    "operation": row.operation,
                    "outcome": row.state,
                },
            )
            for rule, definition in ordered:
                trigger = definition.trigger
                if (
                    trigger.kind == "command_outcome"
                    and row.state in trigger.outcomes
                    and (not trigger.operations or row.operation in trigger.operations)
                ):
                    runner.evaluate(rule, event)
        return [row.id for row in rows]

    def _watch(
        self,
        session: Session,
        rules: list[tuple[RuleRow, RuleDefinition]],
        runner: RuleRunner,
        now: datetime,
        *,
        resumed: bool,
    ) -> None:
        for rule, definition in rules:
            if definition.trigger.kind in SUBJECT_KINDS:
                found: list[RuleEvent] = []
                look = partial(watch_subjects, session, rule, definition, now, resumed=resumed)
                failure = RuleEvent(
                    definition.trigger.kind,
                    f"look:{rule.id}:{now.isoformat()}",
                    definition.scope.network_id,
                    now,
                )
                runner.isolated(rule, failure, lambda f=found, c=look: f.extend(c()))
                for event in found:
                    runner.evaluate(rule, event)

    def _run_retries(
        self, session: Session, rules: dict[str, RuleRow], runner: RuleRunner, now: datetime
    ) -> None:
        due = session.scalars(
            select(RuleAttemptRow)
            .where(RuleAttemptRow.retry_at <= now)
            .order_by(RuleAttemptRow.retry_at, RuleAttemptRow.id)
            .limit(MAX_RETRIES)
        ).all()
        for attempt in due:
            # A retry that fell due while nothing ran is missed, exactly as a schedule is.
            missed = attempt.retry_at is not None and now - attempt.retry_at > LATE_LIMIT
            runner.retry(rules.get(attempt.rule_id), attempt, missed=missed)

    def _report_losses(self, session: Session, runtime: RuleRuntimeRow, now: datetime) -> None:
        dropped, self._dropped = self._dropped, runtime.dropped_signals
        if dropped is None or runtime.dropped_signals > dropped:
            raise_notice(
                session,
                now,
                key=SIGNALS_NOTICE,
                kind="signals",
                severity="warning",
                title="Some rule input was dropped because too much arrived at once",
            )
            announce(session)


def _reported_losses(session: Session, runtime: RuleRuntimeRow) -> int | None:
    """The losses that an earlier process reported, or `None` when some are still unreported.

    Only an engine empties the list of waiting input. A list that is full when the engine
    starts therefore lost input since the last step.
    """
    full = pending_signals(session) >= rule_signals.MAX_PENDING_SIGNALS
    return None if full and runtime.dropped_signals else runtime.dropped_signals


def _guarded[T](call: Callable[[], T]) -> T | None:
    """Skip one unreadable stored value. A database error still ends the whole step."""
    try:
        return call()
    except DBAPIError:
        raise
    except RuntimeError, ValueError, SourceError:
        return None


def _signal_event(session: Session, signal: RuleSignalRow) -> RuleEvent | None:
    message: MessageFacts | None = None
    mqtt_only = signal.mqtt_only
    details = dict(signal.details)
    origin = details.pop("_origin_receipt", None)
    if signal.kind == "message":
        received, mqtt_only = _receptions(session, signal)
        if not received:
            return None
        message = MessageFacts(signal.packet_id or 0, tuple(received))
    else:
        if origin is None and signal.kind == "neighbor_first_reported":
            origin = signal.key.removeprefix("neighbor:")
        # Older first-heard signals had no receipt reference. Only evaluate signals
        # backed by a reception we can still verify.
        if origin is None or live_input(session, origin, signal.occurred_at) is None:
            return None
    return RuleEvent(
        signal.kind,
        signal.key,
        signal.network_id,
        signal.occurred_at,
        node_id=signal.node_id,
        message=message,
        mqtt_only=mqtt_only,
        details=details,
    )


def _receptions(session: Session, signal: RuleSignalRow) -> tuple[list[Reception], bool]:
    entries = reception_entries(signal.receptions)
    if entries is None:
        raise ValueError("invalid reception list")
    received: list[Reception] = []
    mqtt_only = True
    for value in entries:
        if not isinstance(value, dict):
            raise ValueError("invalid reception")
        item = cast(dict[str, Any], value)
        receipt = item["receipt_id"]
        at = item.get("received_at")
        row = live_input(session, receipt, datetime.fromisoformat(at) if at is not None else None)
        if row is None:
            continue
        mqtt_only &= row.payload.get("connection", "mqtt") == "mqtt" or item["via_mqtt"]
        received.append(
            Reception(
                item["source_id"],
                item["channel_index"],
                item["via_mqtt"],
                item["snr_db"],
                item["rssi_dbm"],
                item["hops_away"],
                reception_text(session, receipt),
            )
        )
    return received, mqtt_only


def restart_schedules(rules: list[tuple[RuleRow, RuleDefinition]], now: datetime) -> None:
    """Give every schedule one future occurrence, as if its rule had just been enabled."""
    for rule, definition in rules:
        trigger = definition.trigger
        if isinstance(trigger, IntervalTrigger | ClockTrigger):
            rule.next_run_at = next_occurrence(trigger, now, previous=None)
        rule.checked_at = rule.collecting_since = None
