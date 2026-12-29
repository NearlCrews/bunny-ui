"""Evaluate one rule for one event, and store the run together with everything it caused.

The run, its attempts, its cooldown, and its queued commands commit in the caller's
transaction. A stopped worker therefore leaves all of them or none, and a restart never
has to guess what an earlier evaluation did.
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid7

from bunnyui.domain.command_routing import (
    CHANNEL_MESSAGES,
    ChannelMessage,
    CommandError,
    CommandRequest,
)
from bunnyui.domain.commands import Command, CommandState
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_conditions import TextMatcher
from bunnyui.domain.rule_definition import (
    NotifyAction,
    ReplyAction,
    RequestAction,
    RuleDefinition,
    TapbackAction,
    WatchAction,
)
from bunnyui.domain.rule_events import MAX_EVENT_AGE, Budgets, RuleEvent, World
from bunnyui.domain.rule_limits import TARGET_INTERVALS, Skip
from bunnyui.domain.rule_planning import PlannedAction, RunPlan, plan_retry, plan_run
from bunnyui.storage.command_routes import prepare_channel_route, prepare_node_route
from bunnyui.storage.command_submission import request_fingerprint, submit_command
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.rule_notices import RULE_NOTICE, close_notice, raise_notice
from bunnyui.storage.rule_tables import (
    RETRY_CANCELED,
    RuleAttemptRow,
    RuleCooldownRow,
    RuleRow,
    RuleRunRow,
    RuleVersionRow,
)
from bunnyui.storage.rule_world import gather_world
from bunnyui.storage.work_queue import queue_work
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

# Run records of one rule in an hour. Later ones share a summary, so no flood fills storage.
_NO_BUDGET = Budgets(0, 0)
MAX_RUNS_PER_HOUR = 60
RUN_WINDOW = timedelta(hours=1)
RESPONSE_TTL = timedelta(minutes=2)
DIAGNOSTIC_TTL = timedelta(minutes=10)
RESPONSE_PERIOD_SECONDS = 30
DIAGNOSTIC_PERIOD_SECONDS = 60


def failure_key(rule_id: str) -> str:
    return f"failed:{rule_id}"


def active_definition(session: Session, rule: RuleRow) -> RuleDefinition:
    version = session.get(RuleVersionRow, (rule.id, rule.active_version))
    if version is None:
        raise RuntimeError("an enabled rule has no stored version")
    return decode_definition(version.definition)


def event_facts(event: RuleEvent, world: World, plan: RunPlan | None) -> dict[str, Any]:
    """Copy what a run record shows. Message text is not among it."""
    node = world.nodes.get(event.node_id or "")
    names = {source.id: source.name for source in world.sources}
    source_name = event.details.get("source_name") or names.get(
        event.source_id or "", event.source_id
    )
    return {
        "node": {"id": node.id, "name": node.name} if node is not None else None,
        "source": {"id": event.source_id, "name": source_name}
        if event.source_id is not None
        else None,
        "mqtt_only": event.mqtt_only,
        "receptions": [
            {
                "source_id": item.source_id,
                "source_name": names.get(item.source_id, item.source_id),
                "channel_index": item.channel_index,
                "via_mqtt": item.via_mqtt,
                "snr_db": item.snr_db,
                "hops_away": item.hops_away,
            }
            for item in (event.message.receptions if event.message is not None else ())
        ],
        "conditions": [
            {"path": item.path, "field": item.field, "result": item.result}
            for item in (plan.conditions if plan is not None else ())
        ],
        "details": dict(event.details),
    }


class RuleRunner:
    """Evaluate rules in one engine step, against one time and one runtime state."""

    def __init__(
        self,
        session: Session,
        state: RuntimeState,
        matches: TextMatcher,
        clock: Callable[[], datetime],
    ) -> None:
        self._session, self._state, self._matches = session, state, matches
        self._clock = clock
        self.changed = False

    def evaluate(self, rule: RuleRow, event: RuleEvent) -> None:
        """Run one rule in its own savepoint, so that its failure stops no other rule."""
        self.isolated(rule, event, lambda: self._evaluate(rule, event))

    def isolated(self, rule: RuleRow, event: RuleEvent, work: Callable[[], None]) -> None:
        """Undo and report the work of one rule when it fails."""
        try:
            with self._session.begin_nested():
                work()
        except DBAPIError:
            # A lock timeout or a lost connection concerns the whole step.
            raise
        except Exception:
            self._fail(rule, event, "rule_evaluation_failed")

    def _evaluate(self, rule: RuleRow, event: RuleEvent) -> None:
        definition, now = active_definition(self._session, rule), self._clock()
        if self._seen(rule, event):
            return
        node_ids = {event.node_id} if event.node_id is not None else set[str]()
        world = gather_world(self._session, definition, now, rule_id=rule.id, node_ids=node_ids)
        plan = plan_run(definition, event, world, self._matches)
        if plan is None:
            return
        if plan.outcome == "no_match":
            rule.unmatched += 1
            rule.unmatched_at, rule.unmatched_reason = now, plan.reason
            return
        run = self._record(rule, event, world, plan, keep_acted=definition.policy.max_runs > 0)
        if plan.outcome == "acted":
            self._act(rule, definition, event, plan, run)
        else:
            for position, action in enumerate(plan.actions):
                self._attempt(rule, definition, run, position, action)
        close_notice(self._session, failure_key(rule.id), now)
        self.changed = True

    def _seen(self, rule: RuleRow, event: RuleEvent) -> bool:
        found = select(RuleRunRow.id).where(
            RuleRunRow.rule_id == rule.id, RuleRunRow.event_key == event.key
        )
        return self._session.scalar(found) is not None

    def _record(
        self,
        rule: RuleRow,
        event: RuleEvent,
        world: World | None,
        plan: RunPlan,
        *,
        outcome: str | None = None,
        keep_acted: bool = False,
    ) -> RuleRunRow | None:
        """Add a run record, or count the run in this hour's summary. None means a summary."""
        now = self._clock()
        if rule.window_at is None or not timedelta(0) <= now - rule.window_at < RUN_WINDOW:
            rule.window_at, rule.window_runs, rule.window_summary = now, 0, None
        rule.window_runs += 1
        # Airtime limits sends, and the rate limit bounds the other runs it needs to count.
        sends = any(item.decision == "send" for item in plan.actions)
        counted = keep_acted and plan.outcome == "acted"
        summary = rule.window_runs > MAX_RUNS_PER_HOUR and not (sends or counted)
        if summary and rule.window_summary is not None:
            row = self._session.get(RuleRunRow, rule.window_summary)
            if row is not None and row.version == rule.active_version and "last_at" in row.facts:
                row.repeated += 1
                key = outcome or plan.outcome
                row.facts = {
                    **row.facts,
                    key: row.facts.get(key, 0) + 1,
                    "last_at": now.isoformat(),
                }
                return None
        facts = event_facts(event, world or World(now, _NO_BUDGET), plan)
        row = RuleRunRow(
            id=str(uuid7()),
            rule_id=rule.id,
            version=rule.active_version,
            trigger_kind=event.kind,
            event_key=event.key,
            occurred_at=event.occurred_at,
            started_at=now,
            outcome="summary" if summary else outcome or plan.outcome,
            reason="run_history_limit" if summary else plan.reason,
            next_at=None if summary else plan.next_at,
            repeated=1,
            facts={outcome or plan.outcome: 1, "last_at": now.isoformat()} if summary else facts,
        )
        self._session.add(row)
        self._session.flush()
        if summary:
            rule.window_summary = row.id
            return None
        return row

    def _act(
        self,
        rule: RuleRow,
        definition: RuleDefinition,
        event: RuleEvent,
        plan: RunPlan,
        run: RuleRunRow | None,
    ) -> None:
        acted = False
        refused: str | None = None
        for position, planned in enumerate(plan.actions):
            action = planned
            if planned.decision == "send":
                row, action = self._send(rule, definition, event, run, position, planned)
                refused = refused or row.reason
            elif planned.decision == "apply":
                self._attempt(rule, definition, run, position, planned)
                self._apply(rule, definition, event, planned, run)
            else:
                self._attempt(rule, definition, run, position, planned)
            acted = acted or action.decision != "skip"
        if not acted:
            # The queue found a change that the plan could not see. Nothing happened, so the
            # run starts no cooldown.
            if run is not None:
                run.outcome, run.reason = "skipped", refused
            return
        if plan.cooldown_key is not None and plan.cooldown_until is not None:
            statement = insert(RuleCooldownRow).values(
                rule_id=rule.id, key=plan.cooldown_key, until=plan.cooldown_until
            )
            self._session.execute(
                statement.on_conflict_do_update(
                    index_elements=[RuleCooldownRow.rule_id, RuleCooldownRow.key],
                    set_={"until": statement.excluded.until},
                )
            )

    def _attempt(
        self,
        rule: RuleRow,
        definition: RuleDefinition,
        run: RuleRunRow | None,
        position: int,
        action: PlannedAction,
        *,
        number: int = 1,
    ) -> RuleAttemptRow:
        row = RuleAttemptRow(
            id=str(uuid7()),
            run_id=run.id if run is not None else None,
            rule_id=rule.id,
            position=position,
            action_index=action.index,
            number=number,
            kind=action.kind,
            decision=action.decision,
            reason=action.reason,
            next_at=action.next_at,
            at=self._clock(),
            operation=action.operation.value if action.operation is not None else None,
            source_id=action.source_id,
            source_name=action.source_name,
            physical_id=action.physical_id,
            network_id=definition.scope.network_id,
            target_id=action.target_id,
            target_name=action.target_name,
            target_native_id=action.target_native_id,
            channel_index=action.channel_index,
            airtime_ms=action.airtime_ms if action.decision == "send" else 0,
        )
        # A summarized run has no record that could show this attempt.
        if run is not None:
            self._session.add(row)
            self._session.flush()
        return row

    def _send(
        self,
        rule: RuleRow,
        definition: RuleDefinition,
        event: RuleEvent | None,
        run: RuleRunRow | None,
        position: int,
        action: PlannedAction,
        *,
        number: int = 1,
    ) -> tuple[RuleAttemptRow, PlannedAction]:
        """Queue one command. A refusal by the queue becomes a skip with the same reason."""
        command: Command | None = None
        try:
            with self._session.begin_nested():
                command = self._submit(rule, definition, event, action)
        except CommandError as error:
            action = replace(action, decision="skip", reason=str(error.code), airtime_ms=0)
        row = self._attempt(rule, definition, run, position, action, number=number)
        if command is not None:
            row.command_id = command.request.id
        return row, action

    def _submit(
        self,
        rule: RuleRow,
        definition: RuleDefinition,
        event: RuleEvent | None,
        action: PlannedAction,
    ) -> Command:
        now, planned = self._clock(), definition.actions[action.index]
        operation, channel = action.operation, action.channel_index
        if operation is None or action.source_id is None or channel is None:
            raise RuntimeError("a planned send is incomplete")
        message: ChannelMessage | None = None
        hop_limit: int | None = None
        if operation in CHANNEL_MESSAGES:
            if event is None or event.message is None:
                raise RuntimeError("a channel message has nothing to answer")
            radio, target = prepare_channel_route(
                self._session, definition.scope.network_id, action.source_id, channel
            )
            text = planned.emoji if isinstance(planned, TapbackAction) else None
            text = planned.text if isinstance(planned, ReplyAction) else text
            message = ChannelMessage(event.message.packet_id, text)
        else:
            radio, target = prepare_node_route(
                self._session, action.target_id or "", action.source_id, channel
            )
            hop_limit = planned.hop_limit if isinstance(planned, RequestAction) else None
        request = CommandRequest(
            id=str(uuid7()),
            operation=operation,
            radio=radio,
            target=target,
            created_at=now,
            expires_at=now + (RESPONSE_TTL if message is not None else DIAGNOSTIC_TTL),
            response_timeout_seconds=RESPONSE_PERIOD_SECONDS
            if message is not None
            else DIAGNOSTIC_PERIOD_SECONDS,
            channel_index=channel,
            hop_limit=hop_limit,
            message=message,
        )
        return submit_command(
            self._session,
            self._state,
            request,
            self._clock,
            actor=f"rule:{rule.id}",
            request_key=f"rule.command:{request.id}",
            fingerprint=request_fingerprint(request),
            rule_id=rule.id,
        )

    def _apply(
        self,
        rule: RuleRow,
        definition: RuleDefinition,
        event: RuleEvent,
        planned: PlannedAction,
        run: RuleRunRow | None,
    ) -> None:
        action = definition.actions[planned.index]
        if isinstance(action, NotifyAction):
            # Only a trigger about a connection concerns no node.
            source_id = event.source_id if planned.target_id is None else None
            source_name = event.details.get("source_name") if source_id is not None else None
            raise_notice(
                self._session,
                self._clock(),
                key=f"rule:{rule.id}:{planned.index}:{planned.target_id or source_id or ''}",
                kind=RULE_NOTICE,
                severity=action.severity,
                title=action.title,
                rule_id=rule.id,
                rule_name=definition.name,
                run_id=run.id if run is not None else None,
                node_id=planned.target_id,
                node_name=planned.target_name,
                source_id=source_id,
                source_name=str(source_name) if source_name is not None else None,
            )
        elif isinstance(action, WatchAction):
            queue_work(
                self._session,
                "node.watch",
                {"node_id": planned.target_id, "watched": action.watched},
                f"rule.watch:{uuid7()}",
            )

    def skip(self, rule: RuleRow, event: RuleEvent, reason: str) -> None:
        """Record one run that did not evaluate anything, such as a missed schedule."""
        if not self._seen(rule, event):
            self._record(rule, event, None, RunPlan("skipped", reason))
            self.changed = True

    def _fail(self, rule: RuleRow, event: RuleEvent, reason: str) -> None:
        run = None
        if not self._seen(rule, event):
            run = self._record(rule, event, None, RunPlan("skipped", reason), outcome="failed")
        raise_notice(
            self._session,
            self._clock(),
            key=failure_key(rule.id),
            kind="rule_failed",
            severity="warning",
            title="A rule could not be evaluated",
            rule_id=rule.id,
            rule_name=str(rule.draft.get("name", "")) or None,
            run_id=run.id if run is not None else None,
        )
        self.changed = True

    def unreadable(self, rule: RuleRow, event: RuleEvent) -> None:
        """Report once that a stored version of a rule cannot be used."""
        if not self._seen(rule, event):
            self._fail(rule, event, "stored_rule_invalid")

    def settle(self, rule: RuleRow | None, attempt: RuleAttemptRow, command: Command) -> None:
        """Copy a command's final state, and plan a retry only after `No response`."""
        canceled = attempt.outcome_reason == RETRY_CANCELED
        attempt.outcome, attempt.outcome_reason = command.state.value, command.reason
        self.changed = True
        if (
            rule is None
            or canceled
            or command.state is not CommandState.NO_RESPONSE
            or command.request.operation in CHANNEL_MESSAGES
            or attempt.run_id is None
        ):
            return
        run = self._session.get(RuleRunRow, attempt.run_id)
        if run is None or run.version != rule.active_version:
            return
        policy = active_definition(self._session, rule).policy
        if attempt.number >= policy.max_attempts:
            return
        if self._clock() - command.changed_at > MAX_EVENT_AGE:
            # The period ended while nothing ran. A retry from now would replay the past.
            self.retry(rule, attempt, missed=True)
            return
        # A retry before the target's own interval would only be refused.
        interval = TARGET_INTERVALS.get(command.request.operation, timedelta(0))
        attempt.retry_at = max(
            self._clock() + timedelta(seconds=policy.retry_delay_seconds), attempt.at + interval
        )

    def retry(self, rule: RuleRow | None, attempt: RuleAttemptRow, *, missed: bool) -> None:
        """Send a second request through every check, or record why it was not sent."""
        attempt.retry_at = None
        if rule is not None:
            now = self._clock()
            event = RuleEvent("retry", f"retry:{attempt.id}", attempt.network_id, now)
            self.isolated(rule, event, lambda: self._retry(rule, attempt, missed=missed))

    def _retry(self, rule: RuleRow, attempt: RuleAttemptRow, *, missed: bool) -> None:
        run = self._session.get(RuleRunRow, attempt.run_id) if attempt.run_id else None
        if run is None or run.version != rule.active_version:
            return
        definition, now = active_definition(self._session, rule), self._clock()
        target = attempt.target_id or ""
        world = gather_world(self._session, definition, now, rule_id=rule.id, node_ids={target})
        planned = plan_retry(definition, attempt.action_index, target, world)
        if planned is None:
            return
        if missed:
            planned = replace(
                planned,
                decision="skip",
                reason=Skip.MISSED_OFFLINE.value,
                next_at=None,
                airtime_ms=0,
            )
        position, number = attempt.position, attempt.number + 1
        if planned.decision == "send":
            self._send(rule, definition, None, run, position, planned, number=number)
        else:
            self._attempt(rule, definition, run, position, planned, number=number)
        self.changed = True
