"""Read rules, runs, settings, and the Attention list for the public interface."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from bunnyui.domain.alerts import is_alert
from bunnyui.domain.retention import StorageStage
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import (
    RuleDefinition,
    RuleError,
    RuleIssue,
    Scope,
    SourceHealthTrigger,
)
from bunnyui.domain.rule_limits import BUDGET_WINDOW
from bunnyui.domain.rule_views import (
    Attention,
    AttentionItem,
    AutomationSettings,
    BudgetUse,
    RuleAttempt,
    RuleOrigin,
    RuleRun,
    RuleStatus,
    RuleSummary,
    RunBrief,
    RunFilter,
    RunPage,
    StoredRule,
)
from bunnyui.domain.sources import effective_source_state
from bunnyui.storage.disk_usage import read_storage_status
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.rule_subjects import COLLECTING_STATES
from bunnyui.storage.rule_tables import (
    RuleAttemptRow,
    RuleNotificationRow,
    RuleRow,
    RuleRunRow,
    RuleRuntimeRow,
    RuleVersionRow,
)
from bunnyui.storage.rule_world import acted_runs
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from sqlalchemy import func, literal, or_, select
from sqlalchemy.orm import Session

# The engine steps every second. This long without a step means that rules do not run.
ENGINE_SILENCE = timedelta(seconds=90)
MAX_NOTICES = 50
_MESHTASTIC_ONLY = frozenset(
    {"message", "node_first_heard", "neighbor_first_reported", "freshness", "threshold"}
)


def _last_runs(session: Session, rule_ids: Iterable[str]) -> dict[str, RunBrief]:
    latest = (
        select(func.max(RuleRunRow.sequence))
        .where(RuleRunRow.rule_id == RuleRow.id)
        .correlate(RuleRow)
        .scalar_subquery()
    )
    rows = session.scalars(
        select(RuleRunRow)
        .join(RuleRow, RuleRunRow.sequence == latest)
        .where(RuleRow.id.in_(list(rule_ids)))
    )
    runs = list(rows)
    attempts: dict[str, RuleAttemptRow] = {}
    for item in session.scalars(
        select(RuleAttemptRow)
        .where(RuleAttemptRow.run_id.in_([run.id for run in runs]))
        .order_by(
            (RuleAttemptRow.decision == "send").desc(),
            (RuleAttemptRow.decision == "apply").desc(),
            RuleAttemptRow.position,
            RuleAttemptRow.number,
        )
    ):
        if item.run_id:
            attempts.setdefault(item.run_id, item)
    result: dict[str, RunBrief] = {}
    for row in runs:
        first = attempts.get(row.id)
        # A skipped request can share a run with a notice that did happen.
        if row.outcome == "acted" and first and first.decision != "send":
            first = None
        last_at = row.facts.get("last_at") if row.outcome == "summary" else None
        result[row.rule_id] = RunBrief(
            row.id,
            row.outcome,
            row.reason,
            datetime.fromisoformat(last_at) if last_at else row.started_at,
            first.target_name if first else None,
            first.operation if first else None,
        )
    return result


def _active(session: Session, row: RuleRow) -> RuleDefinition | None:
    if row.active_version is None:
        return None
    version = session.get(RuleVersionRow, (row.id, row.active_version))
    return decode_definition(version.definition) if version is not None else None


def _stored(session: Session, row: RuleRow, last_run: RunBrief | None, now: datetime) -> StoredRule:
    draft, active = decode_definition(row.draft), _active(session, row)
    shown = active if active is not None and row.status == "enabled" else draft
    window = shown.policy.rate_limit_window
    usage = (
        session.scalar(
            select(func.count()).select_from(acted_runs(row.id, now - window).subquery())
        )
        if window
        else 0
    )
    return StoredRule(
        RuleSummary(
            id=row.id,
            revision=row.revision,
            origin=cast(RuleOrigin, row.origin),
            status=cast(RuleStatus, row.status),
            name=shown.name,
            network_id=shown.scope.network_id,
            trigger_kind=shown.trigger.kind,
            transmits=shown.transmits,
            active_version=row.active_version,
            draft_changed=active is not None and active != draft,
            next_run_at=row.next_run_at if row.status == "enabled" else None,
            last_run=last_run,
            runs_in_window=usage or 0,
            unmatched=row.unmatched,
            unmatched_at=row.unmatched_at,
            unmatched_reason=row.unmatched_reason,
            updated_at=row.updated_at,
        ),
        draft,
        active,
    )


def read_rule(session: Session, rule_id: str, now: datetime) -> StoredRule:
    row = session.get(RuleRow, rule_id)
    if row is None:
        raise RuleError("rule_not_found", 404)
    return _stored(session, row, _last_runs(session, (row.id,)).get(row.id), now)


def read_rules(session: Session, now: datetime) -> tuple[RuleSummary, ...]:
    rows = session.scalars(select(RuleRow).order_by(RuleRow.created_at, RuleRow.id)).all()
    last = _last_runs(session, [row.id for row in rows])
    return tuple(_stored(session, row, last.get(row.id), now).summary for row in rows)


def _attempt(row: RuleAttemptRow) -> RuleAttempt:
    return RuleAttempt(
        id=row.id,
        position=row.position,
        number=row.number,
        kind=row.kind,
        decision=row.decision,
        reason=row.reason,
        next_at=row.next_at,
        at=row.at,
        operation=row.operation,
        source_id=row.source_id,
        source_name=row.source_name,
        target_id=row.target_id,
        target_name=row.target_name,
        target_native_id=row.target_native_id,
        channel_index=row.channel_index,
        airtime_ms=row.airtime_ms,
        command_id=row.command_id,
        outcome=row.outcome,
        outcome_reason=row.outcome_reason if row.outcome is not None else None,
        retry_at=row.retry_at,
    )


def _daily_counts(session: Session, rule_id: str, now: datetime) -> tuple[int, int, bool]:
    """Count individual runs and whole summaries. A partial hour gives a lower bound."""
    cutoff = now - timedelta(days=1)
    rows = session.execute(
        select(RuleRunRow.outcome, func.sum(RuleRunRow.repeated))
        .where(
            RuleRunRow.rule_id == rule_id,
            RuleRunRow.started_at > cutoff,
            RuleRunRow.started_at <= now,
            RuleRunRow.outcome.in_(("acted", "skipped")),
        )
        .group_by(RuleRunRow.outcome)
    )
    counts = {kind: int(count) for kind, count in rows}
    acted, skipped = counts.get("acted", 0), counts.get("skipped", 0)
    incomplete = False
    for row in session.scalars(
        select(RuleRunRow).where(
            RuleRunRow.rule_id == rule_id,
            RuleRunRow.outcome == "summary",
            RuleRunRow.started_at > cutoff - timedelta(hours=1),
            RuleRunRow.started_at <= now,
        )
    ):
        facts = row.facts
        last = datetime.fromisoformat(facts["last_at"]) if "last_at" in facts else None
        if row.started_at <= cutoff or (last and last > now):
            incomplete |= last is None or last > cutoff
            continue
        acted += facts.get("acted", 0)
        skipped += facts.get("skipped", 0)
        incomplete |= (
            sum(facts.get(key, 0) for key in ("acted", "skipped", "failed")) < row.repeated
        )
    return acted, skipped, incomplete


def read_runs(
    session: Session, rule_id: str, after: str | None, limit: int, outcome: RunFilter, now: datetime
) -> RunPage:
    if session.get(RuleRow, rule_id) is None:
        raise RuleError("rule_not_found", 404)
    statement = select(RuleRunRow).where(RuleRunRow.rule_id == rule_id)
    if outcome != "all":
        statement = statement.where(
            or_(
                RuleRunRow.outcome == outcome,
                (RuleRunRow.outcome == "summary") & RuleRunRow.facts[outcome].astext.is_not(None),
            )
        )
    if after is not None:
        cursor = session.get(RuleRunRow, after)
        if cursor is None or cursor.rule_id != rule_id:
            raise RuleError("invalid_page_cursor")
        statement = statement.where(RuleRunRow.sequence < cursor.sequence)
    rows = session.scalars(statement.order_by(RuleRunRow.sequence.desc()).limit(limit + 1)).all()
    shown = rows[:limit]
    attempts: dict[str | None, list[RuleAttempt]] = {}
    for item in session.scalars(
        select(RuleAttemptRow)
        .where(RuleAttemptRow.run_id.in_([row.id for row in shown]))
        .order_by(RuleAttemptRow.position, RuleAttemptRow.number)
    ):
        attempts.setdefault(item.run_id, []).append(_attempt(item))
    return RunPage(
        tuple(
            RuleRun(
                id=row.id,
                rule_id=row.rule_id,
                version=row.version,
                trigger_kind=row.trigger_kind,
                occurred_at=row.occurred_at,
                started_at=row.started_at,
                outcome=row.outcome,
                reason=row.reason,
                next_at=row.next_at,
                repeated=row.repeated,
                facts=row.facts,
                attempts=tuple(attempts.get(row.id, ())),
            )
            for row in shown
        ),
        shown[-1].id if len(rows) > limit else None,
        *_daily_counts(session, rule_id, now),
    )


def read_settings(session: Session, now: datetime) -> AutomationSettings:
    runtime, state = session.get(RuleRuntimeRow, 1), session.get(RuntimeState, 1)
    if runtime is None or state is None:
        raise RuleError("runtime_state_unavailable", 503)
    sent = (
        RuleAttemptRow.decision == "send",
        RuleAttemptRow.at > now - BUDGET_WINDOW,
    )
    physical = RuleAttemptRow.physical_id
    radio_rows = session.execute(
        select(
            physical,
            func.sum(RuleAttemptRow.airtime_ms).over(partition_by=physical),
            func.first_value(RuleAttemptRow.source_name).over(
                partition_by=physical,
                order_by=(
                    RuleAttemptRow.source_name.is_(None),
                    RuleAttemptRow.at.desc(),
                    RuleAttemptRow.id.desc(),
                ),
            ),
        )
        .where(*sent, physical.is_not(None))
        .distinct()
        .order_by(physical)
    )
    usage = [
        BudgetUse("radio", str(id), int(used), runtime.source_budget_ms, name)
        for id, used, name in radio_rows
    ]
    network = RuleAttemptRow.network_id
    network_rows = session.execute(
        select(network, func.sum(RuleAttemptRow.airtime_ms))
        .where(*sent)
        .group_by(network)
        .order_by(network)
    )
    usage.extend(
        BudgetUse("network", id, int(used), runtime.network_budget_ms) for id, used in network_rows
    )
    return AutomationSettings(
        revision=runtime.revision,
        automation_paused=runtime.automation_paused,
        transmissions_paused=state.transmissions_paused,
        source_budget_ms=runtime.source_budget_ms,
        network_budget_ms=runtime.network_budget_ms,
        clock_paused_at=runtime.clock_paused_at,
        latest_seen_at=runtime.seen_at,
        ticked_at=runtime.ticked_at,
        dropped_signals=runtime.dropped_signals,
        usage=tuple(usage),
    )


def stored_issues(session: Session, definition: RuleDefinition) -> tuple[RuleIssue, ...]:
    """Name the networks, sources, and nodes of a definition that cannot be used."""
    issues: list[RuleIssue] = []
    scope, trigger = definition.scope, definition.trigger
    network = session.get(NetworkRow, scope.network_id)
    if network is None:
        # An empty selection already has its own issue.
        return (RuleIssue("scope.network_id", "network_unavailable"),) if scope.network_id else ()
    if network.protocol != "meshtastic":
        if trigger.kind in _MESHTASTIC_ONLY:
            issues.append(RuleIssue("trigger.kind", "meshcore_trigger_unsupported"))
        if definition.transmits:
            issues.append(RuleIssue("scope.network_id", "meshcore_operation_unproven"))
    sources = {
        row.id: row
        for row in session.scalars(
            select(SourceConfigurationRow).where(
                SourceConfigurationRow.network_id == scope.network_id
            )
        )
    }
    if not all(id in sources for id in scope.source_ids):
        issues.append(RuleIssue("scope.source_ids", "source_unavailable"))
    radios = [
        row
        for row in sources.values()
        if row.kind == "direct" and (not scope.source_ids or row.id in scope.source_ids)
    ]
    if (trigger.kind == "message" or definition.transmits) and not radios:
        issues.append(RuleIssue("scope.source_ids", "direct_radio_required"))
    for index, action in enumerate(definition.actions):
        if action.kind == "request" and action.target.node_ids:
            known = set(
                session.scalars(
                    select(NodeProjection.id).where(
                        NodeProjection.id.in_(action.target.node_ids),
                        NodeProjection.network_id == scope.network_id,
                    )
                )
            )
            if known != set(action.target.node_ids):
                issues.append(RuleIssue(f"actions.{index}.target.node_ids", "node_unavailable"))
    return tuple(issues)


def _problem(
    kind: str,
    title: str,
    reason: str,
    since: datetime | None,
    *,
    severity: Literal["info", "warning", "critical"] = "warning",
    count: int = 1,
    **named: Any,
) -> AttentionItem:
    id = f"{kind}:{named.get('source_id') or named.get('node_id') or 'installation'}"
    return AttentionItem(id, kind, severity, title, reason, since, since, count, False, **named)


def _identity_problems(session: Session) -> tuple[list[AttentionItem], int]:
    rows = session.execute(
        select(
            NodeIdentityRow.id, NodeProjection.name, NodeIdentityRow.native_id, func.count().over()
        )
        .outerjoin(NodeProjection, NodeProjection.id == NodeIdentityRow.id)
        .where(NodeIdentityRow.identity_state == "conflicted")
        .order_by(NodeIdentityRow.id)
        .limit(MAX_NOTICES)
    ).all()
    return [
        _problem(
            "identity",
            "Public key needs review",
            "identity_review_needed",
            None,
            node_id=node_id,
            node_name=name or (f"!{native_id:08x}" if native_id is not None else node_id),
        )
        for node_id, name, native_id, _ in rows
    ], rows[0][3] if rows else 0


def _connection_alerts(session: Session, *, running: bool) -> list[Scope]:
    """Name the sources whose loss is the task of an alert.

    One lost connection is one alert, so the list of problems leaves these out. Someone who
    turned that alert off does not want to read about the loss here either. No rule runs while
    the clock is held, so only the second reason counts then.
    """
    scopes: list[Scope] = []
    for row in session.scalars(
        select(RuleRow).where(
            RuleRow.alert == "connection",
            # An alert that never ran was not turned off by anyone.
            or_(
                (RuleRow.status == "enabled") & literal(running),
                (RuleRow.status != "enabled") & (RuleRow.latest_version > 0),
            ),
        )
    ):
        definition = _active(session, row) or decode_definition(row.draft)
        trigger = definition.trigger
        if (
            isinstance(trigger, SourceHealthTrigger)
            and trigger.change == "stopped"
            and is_alert(definition)
        ):
            scopes.append(definition.scope)
    return scopes


def _problems(session: Session, now: datetime) -> list[AttentionItem]:
    """Describe what is wrong at present. Each item ends when its cause does."""
    items: list[AttentionItem] = []
    runtime = session.get(RuleRuntimeRow, 1)
    enabled = session.scalar(
        select(func.count()).select_from(RuleRow).where(RuleRow.status == "enabled")
    )
    if (
        runtime is not None
        and enabled
        and runtime.clock_paused_at is None
        and (runtime.ticked_at is None or now - runtime.ticked_at > ENGINE_SILENCE)
    ):
        items.append(
            _problem("engine", "Alerts are not running", "rule_engine_stopped", runtime.ticked_at)
        )
    status = read_storage_status(session)
    # Storage that was never measured is not a problem.
    if status.pressure.stage not in {StorageStage.NORMAL, StorageStage.UNKNOWN}:
        items.append(
            _problem("storage", "Storage is near its limit", status.pressure.stage.value, None)
        )
    running = runtime is not None and runtime.clock_paused_at is None
    alerts = _connection_alerts(session, running=running)
    # An outage that an alert already shows stays one entry.
    shown = set(
        session.scalars(
            select(RuleNotificationRow.source_id)
            .join(RuleRow, RuleRow.id == RuleNotificationRow.rule_id)
            .where(RuleRow.alert == "connection", RuleNotificationRow.closed_at.is_(None))
        )
    )
    for source in session.scalars(
        select(SourceConfigurationRow).order_by(SourceConfigurationRow.id)
    ):
        if not source.settings.get("enabled") or source.id in shown:
            continue
        if any(
            source.network_id == scope.network_id
            and (not scope.source_ids or source.id in scope.source_ids)
            for scope in alerts
        ):
            continue
        health = session.get(SourceHealthRow, source.id)
        state = effective_source_state(
            enabled=True,
            generation=source.generation,
            observed_generation=health.generation if health is not None else None,
            state=health.payload.get("state", "unknown") if health is not None else "unknown",
            observed_at=health.occurred_at if health is not None else None,
            now=now,
        )
        if state not in COLLECTING_STATES:
            items.append(
                _problem(
                    "source",
                    "Not connected",
                    state,
                    health.occurred_at if health is not None else None,
                    source_id=source.id,
                    source_name=str(source.settings.get("name", source.id)),
                )
            )
    return items


def read_attention(session: Session, now: datetime) -> Attention:
    is_open = RuleNotificationRow.closed_at.is_(None)
    total = session.scalar(select(func.count()).select_from(RuleNotificationRow).where(is_open))
    rows = session.scalars(
        select(RuleNotificationRow)
        .where(is_open)
        .order_by(RuleNotificationRow.latest_at.desc(), RuleNotificationRow.id)
        .limit(MAX_NOTICES)
    )
    notices = [
        AttentionItem(
            id=row.id,
            kind=row.kind,
            severity=cast(Literal["info", "warning", "critical"], row.severity),
            title=row.title,
            reason=None,
            first_at=row.first_at,
            latest_at=row.latest_at,
            count=row.count,
            can_acknowledge=True,
            rule_id=row.rule_id,
            rule_name=row.rule_name,
            node_id=row.node_id,
            node_name=row.node_name,
            source_id=row.source_id,
            source_name=row.source_name,
        )
        for row in rows
    ]
    problems = _problems(session, now)
    identities, identity_total = _identity_problems(session)
    runtime = session.get(RuleRuntimeRow, 1)
    offer = runtime is not None and runtime.alerts_offer
    return Attention(
        (*problems, *identities, *notices), len(problems) + identity_total + (total or 0), offer
    )
