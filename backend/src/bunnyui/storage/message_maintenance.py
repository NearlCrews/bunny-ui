"""Remove expired message text and metadata in small batches."""

from datetime import datetime

from bunnyui.domain.messages import (
    FILLABLE_TEXT,
    INPUT_LIFETIME,
    MESSAGE_LIFETIME,
    ConversationKind,
    TextState,
)
from bunnyui.storage.message_ingestion import announce_messages
from bunnyui.storage.message_tables import (
    ConversationRow,
    DecodedPacketRow,
    DecodingJobRow,
    MessageInputRow,
    MessageRetentionRow,
    MessageRow,
    MessageTextRow,
)
from sqlalchemy import Delete, delete, func, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

BATCH = 500


def sweep_messages(session: Session, now: datetime) -> int:
    """Delete one batch of each kind, and return the size of the largest one.

    A message without text keeps its row, so a late copy of an expired message finds it.
    """
    retention = session.get_one(MessageRetentionRow, 1, with_for_update={"read": True})
    texts = list(
        session.scalars(
            select(MessageRow.id)
            .where(
                MessageRow.at <= retention.cutoff(now),
                MessageRow.text_state.in_({TextState.STORED, *FILLABLE_TEXT}),
            )
            .limit(BATCH)
            .with_for_update(of=MessageRow, skip_locked=True)
        )
    )
    if texts:
        session.execute(
            update(MessageRow)
            .where(MessageRow.id.in_(texts))
            .values(text_state=TextState.EXPIRED.value)
        )
        session.execute(delete(MessageTextRow).where(MessageTextRow.message_id.in_(texts)))
        announce_messages(session)
    messages = (
        select(MessageRow.id)
        .where(MessageRow.at < now - MESSAGE_LIFETIME)
        .limit(BATCH)
        .with_for_update(skip_locked=True)
    )
    inputs = (
        select(MessageInputRow.receipt_id)
        .where(MessageInputRow.created_at <= now - INPUT_LIFETIME)
        .limit(BATCH)
        .with_for_update(skip_locked=True)
    )
    # The record of a decoding lasts as long as the packet that it describes.
    decoded = (
        select(DecodedPacketRow.receipt_id)
        .where(DecodedPacketRow.received_at < now - MESSAGE_LIFETIME)
        .limit(BATCH)
    )
    jobs = (
        select(DecodingJobRow.id)
        .where(DecodingJobRow.ended_at < now - MESSAGE_LIFETIME)
        .limit(BATCH)
    )
    return max(
        len(texts),
        _count(session.execute(delete(MessageRow).where(MessageRow.id.in_(messages)))),
        _count(
            session.execute(delete(MessageInputRow).where(MessageInputRow.receipt_id.in_(inputs)))
        ),
        _count(session.execute(_silent_conversations(now))),
        _count(
            session.execute(
                delete(DecodedPacketRow).where(DecodedPacketRow.receipt_id.in_(decoded))
            )
        ),
        _count(session.execute(delete(DecodingJobRow).where(DecodingJobRow.id.in_(jobs)))),
    )


def _silent_conversations(now: datetime) -> Delete:
    """Match direct conversations without messages. A channel keeps its storage choice."""
    silent = (
        select(ConversationRow.id)
        .where(
            ConversationRow.kind == ConversationKind.DIRECT,
            func.coalesce(ConversationRow.latest_at, ConversationRow.created_at)
            < now - MESSAGE_LIFETIME,
            ~ConversationRow.store_text,
            ConversationRow.purged_before.is_(None),
            ~select(MessageRow.id).where(MessageRow.conversation_id == ConversationRow.id).exists(),
        )
        .limit(BATCH)
        .with_for_update(skip_locked=True)
    )
    return delete(ConversationRow).where(ConversationRow.id.in_(silent))


def _count(result: object) -> int:
    return result.rowcount if isinstance(result, CursorResult) else 0
