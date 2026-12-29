"""Store explicit sharing windows independently of message storage."""

from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid7

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_codec import from_json
from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.command_routing import Operation
from bunnyui.domain.commands import IN_FLIGHT_STATES, WAITING_STATES, EvidenceKind
from bunnyui.domain.messages import ConversationKind, MessageOrigin
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.summaries import SummaryDefinition, SummaryKind
from bunnyui.storage.audited_changes import record_audit
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.message_tables import ConversationRow, MessagePolicyRow, MessageRow
from bunnyui.storage.source_tables import NetworkRow
from bunnyui.storage.summary_endings import disable_summary, stop_schedule_runs
from bunnyui.storage.summary_tables import SummaryScheduleRow, SummarySettingsRow, SummarySharingRow
from sqlalchemy import DateTime, SQLColumnExpression, and_, case, cast, func, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session
from sqlalchemy.sql.elements import ColumnElement
from sqlalchemy.sql.selectable import LateralFromClause


@dataclass(frozen=True)
class Sharing:
    enabled: bool = False
    revision: int = 0


def sharing_ready(session: Session, definition: SummaryDefinition) -> bool:
    """Every explicit conversation needs storage and an open sharing window."""
    if definition.kind is SummaryKind.HEALTH:
        return True
    if definition.conversations or definition.kind is SummaryKind.CHANNELS:
        return set(session.scalars(shared_conversations(definition))) == set(
            definition.conversations
        )
    direct = (
        select(SummarySharingRow.target)
        .outerjoin(MessagePolicyRow, SummarySharingRow.target == MessagePolicyRow.network_id)
        .where(
            SummarySharingRow.kind == ConversationKind.DIRECT,
            SummarySharingRow.ended_at.is_(None),
            or_(MessagePolicyRow.network_id.is_(None), MessagePolicyRow.store_direct),
        )
    )
    return session.scalar(direct.limit(1)) is not None


def _window(kind: ConversationKind, target: SQLColumnExpression[str]):
    return (
        select(SummarySharingRow.id)
        .where(SummarySharingRow.kind == kind, SummarySharingRow.target == target)
        .correlate(ConversationRow, MessageRow)
    )


def shared_conversations(definition: SummaryDefinition):
    """Select currently shared conversations before applying any coverage limit."""
    if definition.kind is SummaryKind.CHANNELS:
        target = ConversationRow.id
        kind = ConversationKind.CHANNEL
        stored = ConversationRow.store_text
    else:
        target = ConversationRow.network_id
        kind = ConversationKind.DIRECT
        blocked = (
            select(MessagePolicyRow.network_id)
            .where(MessagePolicyRow.network_id == target, ~MessagePolicyRow.store_direct)
            .correlate(ConversationRow)
        )
        stored = ~blocked.exists()
    active = _window(kind, target).where(SummarySharingRow.ended_at.is_(None)).exists()
    query = select(ConversationRow.id).where(ConversationRow.kind == kind, stored, active)
    if definition.conversations:
        query = query.where(ConversationRow.id.in_(definition.conversations))
    return query


def outgoing_evidence() -> LateralFromClause:
    """Find the time of a reported send or bound it using a peer acknowledgment."""
    item = func.jsonb_array_elements(CommandRow.evidence, type_=JSONB).column_valued(
        joins_implicitly=True
    )
    observed_at = cast(item["observed_at"].astext, DateTime(timezone=True))
    live = item["ingest_class"].astext == "live"
    evidence = (
        select(
            func.min(observed_at)
            .filter(live, item["kind"].astext == EvidenceKind.TRANSMIT_REPORT)
            .label("reported_at"),
            func.min(observed_at)
            .filter(
                live,
                item["kind"].astext == EvidenceKind.ROUTING_ACK,
                item["origin_id"].astext == CommandRow.target_id,
                item["destination_id"].astext == CommandRow.physical_id,
                CommandRow.operation == Operation.DIRECT_TEXT,
            )
            .label("acknowledged_at"),
        )
        .correlate(CommandRow)
        .lateral()
    )
    confirmed_at = func.coalesce(evidence.c.reported_at, evidence.c.acknowledged_at)
    valid = confirmed_at >= CommandRow.dispatched_at
    return (
        select(
            case((valid, confirmed_at)).label("at"),
            func.coalesce(evidence.c.reported_at, CommandRow.dispatched_at).label("earliest_at"),
            (
                CommandRow.state.in_(WAITING_STATES | IN_FLIGHT_STATES) & confirmed_at.is_(None)
            ).label("pending"),
        )
        .select_from(CommandRow)
        .join(evidence, true())
        .where(CommandRow.id == MessageRow.command_id)
        .correlate(MessageRow)
        .lateral()
    )


def message_at(evidence: LateralFromClause) -> ColumnElement[datetime | None]:
    return case((MessageRow.origin == MessageOrigin.RADIO, MessageRow.at), else_=evidence.c.at)


def permitted_messages(
    definition: SummaryDefinition, evidence: LateralFromClause
) -> ColumnElement[bool]:
    """Match first receptions or confirmed sends within an applicable sharing window."""
    kind, target = (
        (ConversationKind.CHANNEL, ConversationRow.id)
        if definition.kind is SummaryKind.CHANNELS
        else (ConversationKind.DIRECT, ConversationRow.network_id)
    )
    at = message_at(evidence)
    earliest_at = case(
        (MessageRow.origin == MessageOrigin.RADIO, MessageRow.at), else_=evidence.c.earliest_at
    )
    shared = (
        _window(kind, target)
        .correlate(evidence)
        .where(
            SummarySharingRow.started_at <= earliest_at,
            or_(SummarySharingRow.ended_at.is_(None), SummarySharingRow.ended_at > at),
        )
        .exists()
    )
    return and_(
        at.is_not(None),
        MessageRow.decoded_by.is_(None),
        ~MessageRow.conflicting,
        MessageRow.origin != MessageOrigin.DECODING,
        or_(
            MessageRow.origin != MessageOrigin.RADIO,
            MessageRow.receptions[0]["ingest_class"].astext.in_(("live", "delayed")),
        ),
        shared,
    )


def permitted_message_ids(
    session: Session, definition: SummaryDefinition, ids: Collection[str]
) -> set[str]:
    """Recheck the source, transmission, and current sharing policy in one read."""
    if definition.kind is SummaryKind.HEALTH or not ids:
        return set()
    evidence = outgoing_evidence()
    return set(
        session.scalars(
            select(MessageRow.id)
            .join(ConversationRow, ConversationRow.id == MessageRow.conversation_id)
            .outerjoin(evidence, MessageRow.command_id.is_not(None))
            .where(
                MessageRow.id.in_(ids),
                ~MessageRow.tapback,
                MessageRow.conversation_id.in_(shared_conversations(definition)),
                permitted_messages(definition, evidence),
            )
        )
    )


class PostgresSummarySharing:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def save(
        self,
        principal: Principal,
        kind: ConversationKind,
        target: str,
        revision: int,
        enabled: bool,
    ) -> Sharing:
        require_permissions(principal, "admin", "messages:read")
        with self._database.session() as session:
            session.get_one(SummarySettingsRow, 1, with_for_update=True)
            self._require_target(session, kind, target)
            current = session.scalar(
                select(SummarySharingRow)
                .where(SummarySharingRow.kind == kind, SummarySharingRow.target == target)
                .order_by(SummarySharingRow.revision.desc())
                .limit(1)
            )
            actual = 0 if current is None else current.revision
            on = current is not None and current.ended_at is None
            if revision != actual:
                raise AnalysisError("summary_sharing_changed", 409)
            if on == enabled:
                return Sharing(on, actual)
            now = self._clock()
            if enabled:
                if current is not None and current.ended_at is not None and now < current.ended_at:
                    raise AnalysisError("storage_clock_backwards", 409)
                current = SummarySharingRow(
                    id=str(uuid7()), kind=kind, target=target, revision=actual + 1, started_at=now
                )
                session.add(current)
            else:
                assert current is not None
                # Make the interval empty if the clock moved back past its start.
                current.ended_at = max(now, current.started_at)
                current.revision += 1
                stop_sharing_schedules(session, kind, target, now)
            record_audit(
                session,
                now,
                principal.id,
                "summary.sharing",
                current.id,
                "on" if enabled else "off",
            )
            return Sharing(enabled, current.revision)

    @staticmethod
    def _require_target(session: Session, kind: ConversationKind, target: str) -> None:
        if kind == ConversationKind.CHANNEL:
            conversation = session.get(ConversationRow, target)
            if conversation is not None and conversation.kind == ConversationKind.CHANNEL:
                return
        else:
            network = session.get(NetworkRow, target)
            if network is not None and network.protocol == Protocol.MESHTASTIC:
                return
        raise AnalysisError("summary_sharing_target_not_found", 404)


def stop_sharing_schedules(
    session: Session,
    kind: ConversationKind,
    target: str,
    now: datetime,
    reason: str = "summary_sharing_off",
) -> None:
    session.get_one(SummarySettingsRow, 1, with_for_update=True)
    summary_kind = SummaryKind.CHANNELS if kind == ConversationKind.CHANNEL else SummaryKind.DIRECT
    schedules = session.scalars(
        select(SummaryScheduleRow)
        .where(
            SummaryScheduleRow.definition["kind"].astext == summary_kind,
            SummaryScheduleRow.next_at.is_not(None),
        )
        .order_by(SummaryScheduleRow.id)
        .with_for_update()
    )
    for row in schedules:
        definition = from_json(SummaryDefinition, row.definition)
        if kind == ConversationKind.CHANNEL:
            selected = target in definition.conversations
        else:
            selected = (
                not definition.conversations
                or session.scalar(
                    select(ConversationRow.id)
                    .where(
                        ConversationRow.network_id == target,
                        ConversationRow.id.in_(definition.conversations),
                    )
                    .limit(1)
                )
                is not None
            )
        if selected:
            disable_summary(row, reason)
            stop_schedule_runs(session, row.id, now, reason)
