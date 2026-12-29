"""Find changes in the state of nodes and sources that a rule watches.

These triggers have no single packet as their cause. A rule compares the present state with
what it already reported, so a duplicate changes nothing. A rule that can do more than show a
notice takes its first look without acting, and so does every look after the engine was
stopped. An alert only shows a notice, so it reports a value that is already past its limit.
"""

from datetime import datetime, timedelta
from typing import Any

from bunnyui.domain.alerts import is_alert
from bunnyui.domain.rule_definition import (
    FreshnessTrigger,
    RuleDefinition,
    SourceHealthTrigger,
    ThresholdTrigger,
)
from bunnyui.domain.rule_events import MAX_EVENT_AGE, RuleEvent
from bunnyui.domain.sources import effective_source_state
from bunnyui.storage.command_routes import mqtt_only_nodes
from bunnyui.storage.rule_notices import end_notices
from bunnyui.storage.rule_tables import NodeHeardRow, RuleRow, RuleSubjectRow
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from sqlalchemy import case, delete, exists, insert, literal, select, update
from sqlalchemy.orm import Session

# Reported changes of one rule in one step. The rest follow in the next steps.
MAX_EVENTS = 20
COLLECTING_STATES = frozenset({"subscribed", "connected", "limited"})
# An older value says too little about the present to show a notice about it.
MAX_ALERT_AGE = timedelta(days=1)
SUBJECT_KINDS = frozenset({"freshness", "threshold", "source_health"})


def _source_states(
    session: Session, definition: RuleDefinition, now: datetime
) -> dict[str, tuple[str, bool]]:
    """Name each enabled source of the rule, and report whether it collects at present."""
    scope = definition.scope
    states: dict[str, tuple[str, bool]] = {}
    for source in session.scalars(
        select(SourceConfigurationRow).where(SourceConfigurationRow.network_id == scope.network_id)
    ):
        if not source.settings.get("enabled") or (
            scope.source_ids and source.id not in scope.source_ids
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
        name = str(source.settings.get("name", source.id))
        states[source.id] = (name, state in COLLECTING_STATES)
    return states


def watch_subjects(
    session: Session, rule: RuleRow, definition: RuleDefinition, now: datetime, *, resumed: bool
) -> list[RuleEvent]:
    """Compare the present state with the stored one, and return what changed.

    `resumed` means that the engine did not run just before, so no earlier time counts.
    """
    trigger = definition.trigger
    if isinstance(trigger, FreshnessTrigger):
        return _freshness(session, rule, definition, trigger, now, resumed=resumed)
    if isinstance(trigger, ThresholdTrigger):
        return _threshold(session, rule, definition, trigger, now, resumed=resumed)
    if isinstance(trigger, SourceHealthTrigger):
        return _source_health(session, rule, definition, trigger, now, resumed=resumed)
    return []


def _freshness(
    session: Session,
    rule: RuleRow,
    definition: RuleDefinition,
    trigger: FreshnessTrigger,
    now: datetime,
    *,
    resumed: bool,
) -> list[RuleEvent]:
    if not any(collects for _, collects in _source_states(session, definition, now).values()):
        # Silence says nothing about a node while nobody listens.
        rule.collecting_since = None
        return []
    # After a pause, a stored status describes the time before it. Correct it silently.
    quiet = rule.collecting_since is None or resumed
    if rule.collecting_since is None or resumed:
        rule.collecting_since = now
    period = timedelta(seconds=trigger.after_seconds)
    cutoff, network_id = now - period, definition.scope.network_id
    subject, heard = RuleSubjectRow, NodeHeardRow
    status = case((heard.heard_at <= cutoff, "silent"), else_="fresh")
    session.execute(
        insert(subject).from_select(
            ["rule_id", "subject_id", "status", "since", "reported"],
            select(literal(rule.id), heard.node_id, status, literal(now), status).where(
                heard.network_id == network_id,
                ~exists().where(subject.rule_id == rule.id, subject.subject_id == heard.node_id),
            ),
        )
    )
    changes = {"returned": ("silent", "fresh", heard.heard_at > cutoff)}
    # A node is silent only after someone listened for the whole period.
    if now - rule.collecting_since >= period:
        changes["silent"] = ("fresh", "silent", heard.heard_at <= cutoff)
    events: list[RuleEvent] = []
    for change, (old, new, condition) in changes.items():
        matching = (
            select(subject.subject_id, heard.heard_at)
            .join(heard, heard.node_id == subject.subject_id)
            .where(subject.rule_id == rule.id, subject.status == old, condition)
        )
        if change == trigger.change and not quiet:
            rows = session.execute(matching.order_by(subject.subject_id).limit(MAX_EVENTS)).all()
            ids = [row.subject_id for row in rows]
            remote = mqtt_only_nodes(session, ids)
            events = [
                RuleEvent(
                    "freshness",
                    f"freshness:{change}:{row.subject_id}:{row.heard_at.isoformat()}",
                    network_id,
                    # A backlog can report an old reception as the latest one.
                    row.heard_at if change == "returned" else now,
                    node_id=row.subject_id,
                    mqtt_only=row.subject_id in remote,
                    details={"change": change, "last_heard_at": row.heard_at.isoformat()},
                )
                for row in rows
            ]
        else:
            ids = list(session.scalars(matching))
        if change != trigger.change:
            end_notices(session, rule.id, ids, now)
        if ids:
            session.execute(
                update(subject)
                .where(subject.rule_id == rule.id, subject.subject_id.in_(ids))
                .values(status=new, reported=new, since=now)
            )
    return events


def _sample(identity: NodeIdentityRow, metric: str, *, alert: bool) -> dict[str, Any] | None:
    # What a connected radio reports about itself can be forged in its name. A notice about it
    # does no harm on the air, so only alerts use it.
    classes = {"live", "local_report"} if alert else {"live"}
    for entry in identity.metrics:
        # A cached or retained value is not a new measurement, whatever its age.
        if entry["name"] == metric and entry.get("ingest_class") in classes:
            return entry if entry.get("received_at") else None
    return None


def _threshold(
    session: Session,
    rule: RuleRow,
    definition: RuleDefinition,
    trigger: ThresholdTrigger,
    now: datetime,
    *,
    resumed: bool,
) -> list[RuleEvent]:
    first = resumed or rule.checked_at is None
    alert = is_alert(definition)
    statement = select(NodeIdentityRow).where(
        NodeIdentityRow.network_id == definition.scope.network_id,
        NodeIdentityRow.protocol == "meshtastic",
        NodeIdentityRow.metadata_at.is_not(None),
    )
    if not first and rule.checked_at is not None:
        # Projection can lag behind reception, so each look overlaps the one before it.
        statement = statement.where(NodeIdentityRow.metadata_at >= rule.checked_at - MAX_EVENT_AGE)
    known = {
        row.subject_id: row
        for row in session.scalars(select(RuleSubjectRow).where(RuleSubjectRow.rule_id == rule.id))
    }
    events: list[RuleEvent] = []
    cleared: set[str] = set()
    above = trigger.direction == "above"
    for identity in session.scalars(statement.order_by(NodeIdentityRow.id)):
        sample = _sample(identity, trigger.metric, alert=alert)
        if sample is None:
            continue
        value = float(sample["value"])
        past = value > trigger.value if above else value < trigger.value
        clear = value <= trigger.clear_value if above else value >= trigger.clear_value
        subject = known.get(identity.id)
        known_past = subject is not None and subject.status == "past"
        if not (clear if known_past else past or subject is None):
            continue
        if past and len(events) >= MAX_EVENTS:
            # The next step looks at the same nodes again.
            break
        measured_at = datetime.fromisoformat(sample["received_at"])
        if alert and past:
            if now - measured_at > MAX_ALERT_AGE:
                # A newer value decides.
                continue
            # The value describes the present, although it can have waited for this look.
            measured_at = now
        if subject is None:
            subject = RuleSubjectRow(rule_id=rule.id, subject_id=identity.id)
            session.add(subject)
        subject.status = subject.reported = "past" if past else "clear"
        subject.since = now
        if known_past:
            cleared.add(identity.id)
        elif past and (alert or not first):
            events.append(
                RuleEvent(
                    "threshold",
                    f"threshold:{identity.id}:{trigger.metric}:{measured_at.isoformat()}",
                    definition.scope.network_id,
                    measured_at,
                    node_id=identity.id,
                    mqtt_only=bool(mqtt_only_nodes(session, (identity.id,))),
                    details={"metric": trigger.metric, "value": value},
                )
            )
    else:
        rule.checked_at = now
    end_notices(session, rule.id, cleared, now)
    return events


def _source_health(
    session: Session,
    rule: RuleRow,
    definition: RuleDefinition,
    trigger: SourceHealthTrigger,
    now: datetime,
    *,
    resumed: bool,
) -> list[RuleEvent]:
    events: list[RuleEvent] = []
    period = timedelta(seconds=trigger.for_seconds)
    states = _source_states(session, definition, now)
    known = select(RuleSubjectRow).where(RuleSubjectRow.rule_id == rule.id)
    # A connection that a person switched off or removed is not a problem.
    ended = {row.subject_id for row in session.scalars(known) if row.subject_id not in states}
    if ended:
        session.execute(
            delete(RuleSubjectRow).where(
                RuleSubjectRow.rule_id == rule.id, RuleSubjectRow.subject_id.in_(ended)
            )
        )
    for source_id, (name, collecting) in sorted(states.items()):
        status = "recovered" if collecting else "stopped"
        subject = session.get(RuleSubjectRow, (rule.id, source_id))
        if subject is None:
            session.add(
                RuleSubjectRow(
                    rule_id=rule.id,
                    subject_id=source_id,
                    status=status,
                    since=now,
                    # An outage that lasts a whole period is news, even if it began earlier.
                    reported="recovered" if trigger.change == "stopped" else status,
                )
            )
            continue
        if resumed or subject.status != status:
            subject.status, subject.since = status, now
        if trigger.change == "stopped" and collecting and subject.reported == "stopped":
            # The notice ends at once, so the next outage is news again.
            subject.reported = status
            ended.add(source_id)
        if subject.status == subject.reported or now - subject.since < period:
            continue
        subject.reported = status
        if status != trigger.change:
            ended.add(source_id)
        else:
            events.append(
                RuleEvent(
                    "source_health",
                    f"source_health:{status}:{source_id}:{subject.since.isoformat()}",
                    definition.scope.network_id,
                    now,
                    source_id=source_id,
                    details={
                        "change": status,
                        "since": subject.since.isoformat(),
                        "source_name": name,
                    },
                )
            )
    end_notices(session, rule.id, ended, now)
    return events
