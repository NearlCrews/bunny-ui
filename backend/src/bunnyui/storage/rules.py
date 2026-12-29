"""Store rules and change what the engine runs.

`rule_changes` holds the locks and the steps that these changes share.
"""

from collections.abc import Callable, Iterable
from dataclasses import asdict
from datetime import datetime
from typing import Any
from uuid import uuid7

from bunnyui.domain.alerts import Alerts, NewAlert
from bunnyui.domain.observations import utc_now
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.rule_catalog import ChannelOption, RuleRadio
from bunnyui.domain.rule_codec import decode_definition, encode_definition
from bunnyui.domain.rule_definition import RuleDefinition, RuleError
from bunnyui.domain.rule_views import (
    Attention,
    AutomationSettings,
    RuleContext,
    RuleOrigin,
    RuleSummary,
    RuleVersion,
    RunFilter,
    RunPage,
    SettingsChange,
    StoredRule,
)
from bunnyui.storage.alerts import (
    add_alert,
    answer_offer,
    close_empty_offer,
    read_alerts,
    remember_choice,
)
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.database import Database
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.rule_changes import (
    add_rule,
    enable_draft,
    lock_rule,
    lock_runtime,
    start,
    stop,
    stop_retries,
    stop_waiting,
)
from bunnyui.storage.rule_engine import CLOCK_NOTICE, restart_schedules
from bunnyui.storage.rule_notices import announce, close_notice
from bunnyui.storage.rule_runs import active_definition
from bunnyui.storage.rule_tables import (
    RuleNotificationRow,
    RuleRow,
    RuleVersionRow,
)
from bunnyui.storage.rule_views import (
    read_attention,
    read_rule,
    read_rules,
    read_runs,
    read_settings,
    stored_issues,
)
from bunnyui.storage.rule_world import gather_world, radio_options
from bunnyui.storage.sources import release_request
from sqlalchemy import select
from sqlalchemy.orm import Session


def _require_checked(checked: bool) -> None:
    """Refuse a revision that appeared after the caller's permission and validity checks."""
    if not checked:
        raise RuleError("revision_conflict", 409)


class PostgresRuleRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def rules(self) -> tuple[RuleSummary, ...]:
        with self._database.session("REPEATABLE READ") as session:
            return read_rules(session, self._clock())

    def radio_options(self) -> tuple[tuple[ChannelOption, ...], tuple[RuleRadio, ...]]:
        with self._database.session() as session:
            return radio_options(session)

    def rule(self, rule_id: str) -> StoredRule:
        with self._database.session("REPEATABLE READ") as session:
            return read_rule(session, rule_id, self._clock())

    def version(self, rule_id: str, version: int) -> RuleVersion:
        with self._database.session() as session:
            row = session.get(RuleVersionRow, (rule_id, version))
            if row is None:
                raise RuleError("rule_version_not_found", 404)
            return RuleVersion(
                rule_id,
                version,
                decode_definition(row.definition),
                row.enabled_at,
                row.enabled_by,
            )

    def runs(
        self, rule_id: str, after: str | None, limit: int, outcome: RunFilter = "all"
    ) -> RunPage:
        with self._database.session("REPEATABLE READ") as session:
            return read_runs(session, rule_id, after, limit, outcome, self._clock())

    def settings(self) -> AutomationSettings:
        with self._database.session("REPEATABLE READ") as session:
            return read_settings(session, self._clock())

    def attention(self) -> Attention:
        with self._database.session("REPEATABLE READ") as session:
            return read_attention(session, self._clock())

    def context(
        self, definition: RuleDefinition, rule_id: str | None, node_ids: Iterable[str]
    ) -> RuleContext:
        with self._database.session("REPEATABLE READ") as session:
            return RuleContext(
                stored_issues(session, definition),
                gather_world(
                    session, definition, self._clock(), rule_id=rule_id, node_ids=node_ids
                ),
            )

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[Session, datetime], tuple[str, str]],
    ) -> str:
        """Apply a change once, and return the ID that it concerns. A retry applies nothing."""
        key = f"{action}:{selection_fingerprint([actor, request_key])}"
        fingerprint = selection_fingerprint(request)
        with self._database.session() as session:
            prior = lookup_request(
                session, key, fingerprint, expire=release_request, clock=self._clock
            )
            if prior is not None:
                return str(prior["id"])
            now = self._clock()
            id, result = apply(session, now)
            session.add(
                AuditRow(
                    id=str(uuid7()),
                    occurred_at=now,
                    actor_id=actor,
                    action=action,
                    target_id=id,
                    result=result,
                )
            )
            remember_request(session, key, fingerprint, {"id": id}, now)
            announce(session)
            return id

    def _change_rule(
        self,
        action: str,
        rule_id: str,
        revision: int,
        actor: str,
        request_key: str,
        apply: Callable[[Session, RuleRow, datetime], str],
        request: Any = None,
    ) -> StoredRule:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = lock_rule(session, rule_id, revision)
            result = apply(session, row, now)
            row.revision += 1
            row.updated_at, row.updated_by = now, actor
            return row.id, result

        self._change(action, actor, request_key, [rule_id, revision, request], change)
        return self.rule(rule_id)

    def create(
        self, definition: RuleDefinition, origin: RuleOrigin, actor: str, request_key: str
    ) -> StoredRule:
        draft = encode_definition(definition)

        def change(session: Session, now: datetime) -> tuple[str, str]:
            lock_runtime(session)
            row = add_rule(session, definition, origin, actor, now)
            return row.id, "draft"

        return self.rule(self._change("rule.create", actor, request_key, [origin, draft], change))

    def save(
        self,
        rule_id: str,
        revision: int,
        definition: RuleDefinition,
        actor: str,
        request_key: str,
    ) -> StoredRule:
        draft = encode_definition(definition)

        def change(session: Session, row: RuleRow, _now: datetime) -> str:
            # The enabled version keeps running until the owner enables this draft.
            row.draft = draft
            close_empty_offer(session, row)
            return "draft"

        return self._change_rule("rule.save", rule_id, revision, actor, request_key, change, draft)

    def delete(self, rule_id: str, revision: int, actor: str, request_key: str) -> None:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = lock_rule(session, rule_id, revision)
            stop(session, row, now)
            remember_choice(session, row, on=False)
            session.delete(row)
            return rule_id, "deleted"

        self._change("rule.delete", actor, request_key, [rule_id, revision], change)

    def enable(
        self, rule_id: str, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> StoredRule:
        def change(session: Session, row: RuleRow, now: datetime) -> str:
            _require_checked(checked)
            enable_draft(session, row, actor, now)
            remember_choice(session, row, on=True)
            return f"version-{row.latest_version}"

        return self._change_rule("rule.enable", rule_id, revision, actor, request_key, change)

    def disable(self, rule_id: str, revision: int, actor: str, request_key: str) -> StoredRule:
        def change(session: Session, row: RuleRow, now: datetime) -> str:
            if row.status == "disabled":
                raise RuleError("rule_not_active", 409)
            stop(session, row, now)
            row.status, row.active_version = "disabled", None
            row.network_id = row.trigger_kind = None
            row.reads_text = False
            remember_choice(session, row, on=False)
            return "disabled"

        return self._change_rule("rule.disable", rule_id, revision, actor, request_key, change)

    def pause(self, rule_id: str, revision: int, actor: str, request_key: str) -> StoredRule:
        def change(session: Session, row: RuleRow, now: datetime) -> str:
            if row.status != "enabled":
                raise RuleError("rule_not_active", 409)
            stop(session, row, now)
            row.status = "paused"
            remember_choice(session, row, on=False)
            return "paused"

        return self._change_rule("rule.pause", rule_id, revision, actor, request_key, change)

    def resume(
        self, rule_id: str, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> StoredRule:
        def change(session: Session, row: RuleRow, now: datetime) -> str:
            _require_checked(checked)
            if row.status != "paused":
                raise RuleError("rule_not_paused", 409)
            definition = active_definition(session, row)
            start(session, row, row.active_version or 0, definition, now)
            remember_choice(session, row, on=True)
            return "enabled"

        return self._change_rule("rule.resume", rule_id, revision, actor, request_key, change)

    def save_settings(
        self, change: SettingsChange, revision: int, actor: str, request_key: str, *, checked: bool
    ) -> AutomationSettings:
        def apply(session: Session, now: datetime) -> tuple[str, str]:
            _require_checked(checked)
            runtime = lock_runtime(session)
            if runtime.revision != revision:
                raise RuleError("revision_conflict", 409)
            if change.accept_clock:
                rules = session.scalars(
                    select(RuleRow)
                    .where(RuleRow.status == "enabled")
                    .order_by(RuleRow.id)
                    .with_for_update()
                ).all()
                restart_schedules([(row, active_definition(session, row)) for row in rules], now)
                runtime.seen_at, runtime.clock_paused_at = now, None
                close_notice(session, CLOCK_NOTICE, now)
            if change.automation_paused and not runtime.automation_paused:
                stop_waiting(session, now)
                stop_retries(session)
            runtime.automation_paused = change.automation_paused
            runtime.source_budget_ms = change.source_budget_ms
            runtime.network_budget_ms = change.network_budget_ms
            runtime.revision += 1
            return "automation", "paused" if change.automation_paused else "saved"

        self._change("rule.settings", actor, request_key, [revision, asdict(change)], apply)
        return self.settings()

    def alerts(self) -> Alerts:
        with self._database.session("REPEATABLE READ") as session:
            return read_alerts(session)

    def add_alert(self, alert: NewAlert, actor: str, request_key: str) -> Alerts:
        def apply(session: Session, now: datetime) -> tuple[str, str]:
            return add_alert(session, alert, actor, now), "enabled"

        self._change("alert.create", actor, request_key, asdict(alert), apply)
        return self.alerts()

    def answer_offer(self, accept: bool, actor: str, request_key: str) -> Alerts:
        def apply(session: Session, now: datetime) -> tuple[str, str]:
            answer_offer(session, accept, actor, now)
            return "alerts", "enabled" if accept else "declined"

        self._change("alert.offer", actor, request_key, [accept], apply)
        return self.alerts()

    def acknowledge(self, notice_id: str, actor: str, request_key: str) -> None:
        def apply(session: Session, now: datetime) -> tuple[str, str]:
            row = session.get(RuleNotificationRow, notice_id, with_for_update=True)
            if row is None:
                raise RuleError("notice_not_found", 404)
            if row.closed_at is None:
                row.closed_at, row.closed_by = now, actor
            return notice_id, "acknowledged"

        self._change("rule.acknowledge", actor, request_key, [notice_id], apply)
