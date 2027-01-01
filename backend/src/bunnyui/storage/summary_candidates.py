"""Find eligible metadata in PostgreSQL and fetch only bounded samples of text."""

from datetime import datetime

from bunnyui.domain.messages import TextState
from bunnyui.domain.summaries import MAX_CONVERSATIONS, MAX_PERIOD, SummaryWork
from bunnyui.domain.summary_payload import CONVERSATION_MESSAGES, SENDER_MESSAGES
from bunnyui.storage.message_tables import ConversationRow, MessageRow, MessageTextRow
from bunnyui.storage.summary_sharing import (
    message_at,
    outgoing_evidence,
    permitted_messages,
    shared_conversations,
)
from bunnyui.storage.summary_tables import SummaryRunRow
from sqlalchemy import BigInteger, case, cast, func, literal, or_, select, true
from sqlalchemy.dialects.postgresql import JSONB, distinct_on
from sqlalchemy.orm import Session
from sqlalchemy.sql.selectable import CTE


def candidates(session: Session, work: SummaryWork, cutoff: datetime) -> CTE:
    period = work.period
    definition = work.schedule.definition
    first = session.scalar(
        select(func.min(SummaryRunRow.since)).where(SummaryRunRow.schedule_id == work.schedule.id)
    )
    floor = max(first or period.since, period.until - MAX_PERIOD)
    watermarks = literal(period.sequences, type_=JSONB)
    watermark = func.coalesce(cast(watermarks[ConversationRow.id].astext, BigInteger), 0)
    pending = outgoing_evidence()
    pending_at = message_at(pending)
    # Do not advance past an unfinished send or a message whose time is beyond this period.
    boundary = (
        select(func.min(MessageRow.sequence).label("sequence"))
        .select_from(MessageRow)
        .outerjoin(pending, MessageRow.command_id.is_not(None))
        .where(
            MessageRow.conversation_id == ConversationRow.id,
            MessageRow.sequence > watermark,
            or_(MessageRow.at > period.until, MessageRow.command_id.is_not(None)),
            or_(pending_at > period.until, pending.c.pending),
        )
        .correlate(ConversationRow)
        .lateral("summary_boundary")
    )
    evidence = outgoing_evidence()
    at = message_at(evidence)
    return (
        select(
            MessageRow.id,
            MessageRow.conversation_id,
            MessageRow.sequence,
            at.label("at"),
            func.coalesce(evidence.c.earliest_at, at).label("earliest_at"),
            MessageRow.sender_id,
            MessageRow.tapback,
            case((MessageRow.at <= cutoff, TextState.EXPIRED), else_=MessageRow.text_state).label(
                "text_state"
            ),
            MessageRow.packet_id,
            MessageRow.reply_to,
        )
        .select_from(ConversationRow)
        .join(boundary, true())
        .join(MessageRow, MessageRow.conversation_id == ConversationRow.id)
        .outerjoin(evidence, MessageRow.command_id.is_not(None))
        .where(
            MessageRow.conversation_id.in_(shared_conversations(definition)),
            MessageRow.sequence > watermark,
            or_(MessageRow.at.between(floor, period.until), MessageRow.command_id.is_not(None)),
            at.between(floor, period.until),
            or_(boundary.c.sequence.is_(None), MessageRow.sequence < boundary.c.sequence),
            permitted_messages(definition, evidence),
        )
        .cte("summary_candidates")
    )


def coverage(session: Session, pending: CTE):
    has_text = (
        select(MessageTextRow.message_id).where(MessageTextRow.message_id == pending.c.id).exists()
    )
    stored = (pending.c.text_state == TextState.STORED) & has_text
    all_conversations = (
        select(
            pending.c.conversation_id,
            func.max(pending.c.sequence).label("sequence"),
            func.count().filter(stored).label("stored"),
            func.count().filter(~stored).label("not_stored"),
            func.min(pending.c.at).label("oldest"),
        )
        .where(~pending.c.tapback)
        .group_by(pending.c.conversation_id)
        .subquery()
    )
    return session.execute(
        select(
            all_conversations,
            func.sum(all_conversations.c.stored).over().label("total"),
            func.sum(all_conversations.c.not_stored).over().label("missing"),
        )
        .order_by(all_conversations.c.oldest, all_conversations.c.conversation_id)
        .limit(MAX_CONVERSATIONS)
    ).all()


def sample(session: Session, pending: CTE, conversation: str):
    """Take one row from each equal-sized chronological group before reading its body."""
    bounded = (
        select(
            pending.c.id,
            pending.c.sender_id,
            pending.c.at,
            func.ntile(SENDER_MESSAGES)
            .over(partition_by=pending.c.sender_id, order_by=(pending.c.at, pending.c.id))
            .label("bucket"),
        )
        .join(MessageTextRow, MessageTextRow.message_id == pending.c.id)
        .where(
            pending.c.conversation_id == conversation,
            ~pending.c.tapback,
            pending.c.text_state == TextState.STORED,
        )
        .subquery()
    )
    partition = (bounded.c.sender_id, bounded.c.bucket)
    unique = (
        select(bounded.c.id, bounded.c.at)
        .ext(distinct_on(*partition))
        .order_by(*partition, bounded.c.at, bounded.c.id)
        .subquery()
    )
    buckets = select(
        unique.c.id,
        unique.c.at,
        func.ntile(CONVERSATION_MESSAGES).over(order_by=(unique.c.at, unique.c.id)).label("bucket"),
    ).subquery()
    chosen = (
        select(buckets.c.id, buckets.c.at)
        .ext(distinct_on(buckets.c.bucket))
        .order_by(buckets.c.bucket, buckets.c.at, buckets.c.id)
        .subquery()
    )
    return session.execute(
        select(MessageRow, MessageTextRow.body, chosen.c.at, pending.c.earliest_at)
        .join(chosen, chosen.c.id == MessageRow.id)
        .join(pending, pending.c.id == MessageRow.id)
        .join(MessageTextRow, MessageTextRow.message_id == MessageRow.id)
        .order_by(chosen.c.at, MessageRow.id)
    ).all()


def tapbacks(
    session: Session, pending: CTE, conversation: str, packets: set[int]
) -> dict[int, int]:
    if not packets:
        return {}
    rows = session.execute(
        select(pending.c.reply_to, func.count())
        .where(
            pending.c.conversation_id == conversation,
            pending.c.tapback,
            pending.c.reply_to.in_(packets),
        )
        .group_by(pending.c.reply_to)
    )
    return {packet: count for packet, count in rows}


def unambiguous_packets(session: Session, conversation: str, packets: set[int]) -> set[int]:
    if not packets:
        return set()
    return {
        value
        for value in session.scalars(
            select(MessageRow.packet_id)
            .where(MessageRow.conversation_id == conversation, MessageRow.packet_id.in_(packets))
            .group_by(MessageRow.packet_id)
            .having(func.count() == 1)
        )
        if value is not None
    }
