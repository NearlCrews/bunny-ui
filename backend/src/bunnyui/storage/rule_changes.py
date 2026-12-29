"""The steps that every change of a rule shares: its locks, its start, and its end.

A change takes its locks in the engine's order: the engine's state, then rules by ID, and
then commands. A change therefore waits for one engine step at most, and the engine never
evaluates a rule that is only half changed.
"""

from datetime import datetime
from uuid import uuid7

from bunnyui.domain.commands import cancel
from bunnyui.domain.rule_codec import decode_definition, encode_definition
from bunnyui.domain.rule_definition import RuleDefinition, RuleError
from bunnyui.domain.rule_views import MAX_RULES, RuleOrigin
from bunnyui.storage.command_codec import decode_command, write_progress
from bunnyui.storage.command_tables import CommandRow, CommandTextRow
from bunnyui.storage.command_transactions import WAITING_COMMANDS, lock_commands
from bunnyui.storage.rule_engine import restart_schedules
from bunnyui.storage.rule_notices import close_rule_notices
from bunnyui.storage.rule_tables import (
    RETRY_CANCELED,
    RuleAttemptRow,
    RuleRow,
    RuleRuntimeRow,
    RuleSubjectRow,
    RuleVersionRow,
)
from sqlalchemy import ColumnElement, case, delete, func, or_, select, update
from sqlalchemy.orm import Session


def lock_runtime(session: Session) -> RuleRuntimeRow:
    row = session.scalar(select(RuleRuntimeRow).where(RuleRuntimeRow.id == 1).with_for_update())
    if row is None:
        raise RuleError("runtime_state_unavailable", 503)
    return row


def lock_rule(session: Session, rule_id: str, revision: int) -> RuleRow:
    lock_runtime(session)
    row = session.scalar(select(RuleRow).where(RuleRow.id == rule_id).with_for_update())
    if row is None:
        raise RuleError("rule_not_found", 404)
    if row.revision != revision:
        raise RuleError("revision_conflict", 409)
    return row


def stop_waiting(session: Session, now: datetime, *criteria: ColumnElement[bool]) -> None:
    """Cancel automated commands that were not sent. A sent one cannot be recalled."""
    rows = lock_commands(session, WAITING_COMMANDS, CommandRow.rule_id.is_not(None), *criteria)
    for row in rows:
        write_progress(row, cancel(decode_command(row), now))
    if rows:
        session.execute(
            delete(CommandTextRow).where(CommandTextRow.command_id.in_([row.id for row in rows]))
        )


def stop_retries(session: Session, *criteria: ColumnElement[bool]) -> None:
    """Clear scheduled retries and disallow new retries for outstanding sends."""
    pending = RuleAttemptRow.command_id.is_not(None) & RuleAttemptRow.outcome.is_(None)
    session.execute(
        update(RuleAttemptRow)
        .where(or_(pending, RuleAttemptRow.retry_at.is_not(None)), *criteria)
        .values(
            retry_at=None,
            outcome_reason=case((pending, RETRY_CANCELED), else_=RuleAttemptRow.outcome_reason),
        )
    )


def stop(session: Session, rule: RuleRow, now: datetime) -> None:
    """Drop everything that the active version still planned to do."""
    stop_waiting(session, now, CommandRow.rule_id == rule.id)
    stop_retries(session, RuleAttemptRow.rule_id == rule.id)
    rule.next_run_at = None
    # Nothing would end these notices after the rule stops watching.
    close_rule_notices(session, rule.id, now)


def start(
    session: Session, rule: RuleRow, version: int, definition: RuleDefinition, now: datetime
) -> None:
    """Begin as if nothing had happened before, so that no old state is an event."""
    rule.status, rule.active_version = "enabled", version
    session.execute(delete(RuleSubjectRow).where(RuleSubjectRow.rule_id == rule.id))
    close_rule_notices(session, rule.id, now)
    rule.network_id = definition.scope.network_id
    rule.trigger_kind = definition.trigger.kind
    rule.reads_text = definition.reads_text
    restart_schedules([(rule, definition)], now)


def add_rule(
    session: Session,
    definition: RuleDefinition,
    origin: RuleOrigin,
    actor: str,
    now: datetime,
    *,
    alert: str | None = None,
) -> RuleRow:
    """Store a rule that is switched off. The caller holds the engine's state."""
    if (session.scalar(select(func.count()).select_from(RuleRow)) or 0) >= MAX_RULES:
        raise RuleError("rule_limit", 409)
    row = RuleRow(
        id=str(uuid7()),
        revision=1,
        origin=origin,
        alert=alert,
        draft=encode_definition(definition),
        status="disabled",
        latest_version=0,
        created_at=now,
        updated_at=now,
        updated_by=actor,
    )
    session.add(row)
    session.flush()
    return row


def enable_draft(session: Session, row: RuleRow, actor: str, now: datetime) -> None:
    """Run the present draft, as a new version if it differs from the latest one."""
    latest = session.get(RuleVersionRow, (row.id, row.latest_version))
    if latest is None or latest.definition != row.draft:
        row.latest_version += 1
        session.add(
            RuleVersionRow(
                rule_id=row.id,
                version=row.latest_version,
                definition=row.draft,
                enabled_at=now,
                enabled_by=actor,
            )
        )
    if row.active_version is not None:
        stop(session, row, now)
    start(session, row, row.latest_version, decode_definition(row.draft), now)
