"""Conversations, messages, and the text of messages, apart from packet history.

No table here refers to history, whose partitions expire on their own schedule. Only
`message_text` and `message_input` hold text. Deleting text leaves the message, so that a
late copy finds the deletion instead of storing the text again.
"""

from datetime import datetime, timedelta
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

TABLE_NAMES = (
    "message_policy",
    "conversation",
    "message",
    "message_text",
    "message_input",
    "message_read",
    "decoding_job",
    "decoded_packet",
)
# The longest text that a packet can carry, in bytes, so also its longest length in characters.
MAX_BODY = 240
# A message that nobody can read, or a reaction, is not worth a count.
UNREAD = text("counts_as_unread AND text_state = 'stored' AND NOT tapback")
# A reply is worth a look even when its text is not stored.
RECEIVED = text("counts_as_unread AND NOT tapback")


class MessagePolicyRow(Base):
    """What a network stores. A network without a row stores its direct messages."""

    __tablename__ = "message_policy"
    network_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    store_direct: Mapped[bool] = mapped_column(Boolean, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # Everything before this time was deleted, also in conversations that do not exist yet.
    purged_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MessageRetentionRow(Base):
    __tablename__ = "message_retention"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_message_retention_singleton"),
        CheckConstraint("days BETWEEN 1 AND 90", name="ck_message_retention_days"),
        CheckConstraint("revision >= 0", name="ck_message_retention_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    days: Mapped[int] = mapped_column(Integer, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    expired_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def cutoff(self, now: datetime) -> datetime:
        current = now - timedelta(days=self.days)
        return max(current, self.expired_through or current)


class ConversationRow(Base):
    __tablename__ = "conversation"
    __table_args__ = (
        CheckConstraint(
            "(kind = 'channel' AND channel IS NOT NULL AND first_node_id IS NULL "
            "AND second_node_id IS NULL) OR (kind = 'direct' AND channel IS NULL "
            "AND first_node_id IS NOT NULL AND second_node_id IS NOT NULL AND NOT store_text)",
            name="ck_conversation_identity",
        ),
        Index("ix_conversation_latest", text("latest_at DESC NULLS LAST"), text("id DESC")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    channel: Mapped[str | None] = mapped_column(String(120))
    first_node_id: Mapped[str | None] = mapped_column(String(20))
    second_node_id: Mapped[str | None] = mapped_column(String(20))
    # Channels only. A direct conversation follows the policy of its network.
    store_text: Mapped[bool] = mapped_column(Boolean, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    purged_before: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Only migrated channels that turned on by default have this fence.
    save_text_after: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    latest_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MessageRow(Base):
    """One logical message, however many sources received it."""

    __tablename__ = "message"
    __table_args__ = (
        UniqueConstraint("sequence", name="uq_message_sequence"),
        UniqueConstraint("command_id", name="uq_message_command"),
        CheckConstraint("jsonb_array_length(receptions) <= 16", name="ck_message_receptions"),
        Index("ix_message_page", "conversation_id", "at", "id"),
        Index("ix_message_packet", "network_id", "packet_id", "sender_id"),
        Index("ix_message_age", "at"),
        Index(
            "ix_message_unread",
            "conversation_id",
            "sequence",
            postgresql_where=UNREAD,
        ),
        Index(
            "ix_message_received",
            "conversation_id",
            "sequence",
            postgresql_where=RECEIVED,
        ),
        Index(
            "ix_message_tapbacks",
            "conversation_id",
            "reply_to",
            "at",
            "id",
            postgresql_where=text("tapback AND reply_to IS NOT NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # The order of storage. Read state uses it, so a message that arrives late is unread.
    sequence: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversation.id", ondelete="CASCADE"), nullable=False
    )
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    sender_id: Mapped[str] = mapped_column(String(20), nullable=False)
    # Unknown until a radio sends the message.
    packet_id: Mapped[int | None] = mapped_column(BigInteger)
    # The first reception, or the time when a person or an app asked to send it.
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    outgoing: Mapped[bool] = mapped_column(Boolean, nullable=False)
    command_id: Mapped[str | None] = mapped_column(String(80))
    counts_as_unread: Mapped[bool] = mapped_column(Boolean, nullable=False)
    text_state: Mapped[str] = mapped_column(String(20), nullable=False)
    # A keyed digest of the received payload. It tells copies from another message.
    fingerprint: Mapped[str | None] = mapped_column(String(64))
    fingerprint_kind: Mapped[str | None] = mapped_column(String(120))
    # Two different payloads had the same sender and packet ID at the same time.
    conflicting: Mapped[bool] = mapped_column(Boolean, nullable=False)
    reply_to: Mapped[int | None] = mapped_column(BigInteger)
    tapback: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Public-key encryption proved the sender to the radio that reported the message.
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    receptions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    # The job, the key entry, and the time, for a message that was decoded later.
    decoded_by: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))


class MessageTextRow(Base):
    __tablename__ = "message_text"
    message_id: Mapped[str] = mapped_column(
        ForeignKey("message.id", ondelete="CASCADE"), primary_key=True
    )
    body: Mapped[str] = mapped_column(String(MAX_BODY), nullable=False)


class MessageInputRow(Base):
    """What one admitted reception says about a message, until the projector stores it."""

    __tablename__ = "message_input"
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    # Absent when the conversation does not store text.
    body: Mapped[str | None] = mapped_column(String(MAX_BODY))
    reply_to: Mapped[int | None] = mapped_column(BigInteger)
    tapback: Mapped[bool] = mapped_column(Boolean, nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class MessageReadRow(Base):
    """How far one account came in a conversation. Neither position ever moves back."""

    __tablename__ = "message_read"
    account_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    conversation_id: Mapped[str] = mapped_column(
        ForeignKey("conversation.id", ondelete="CASCADE"), primary_key=True
    )
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Replies and mentions up to here were reviewed, whatever was read.
    reviewed_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )


class DecodingJobRow(Base):
    """One pass over the stored packets of a network with one channel key."""

    __tablename__ = "decoding_job"
    __table_args__ = (
        # Two jobs with the same key would only repeat each other.
        Index(
            "uq_decoding_job_running",
            "channel_id",
            unique=True,
            postgresql_where=text("state = 'running'"),
        ),
        Index("ix_decoding_job_created", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    # The key entry, which can be deleted or replaced while its results remain.
    channel_id: Mapped[str] = mapped_column(String(120), nullable=False)
    channel_name: Mapped[str] = mapped_column(String(120), nullable=False)
    key_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    code: Mapped[str | None] = mapped_column(String(80))
    # The last packet that was examined.
    reached: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reached_receipt: Mapped[str] = mapped_column(String(36), nullable=False)
    examined: Mapped[int] = mapped_column(BigInteger, nullable=False)
    decoded: Mapped[int] = mapped_column(BigInteger, nullable=False)
    messages: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    # Jobs take turns, so the one that waited longest is next.
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DecodedPacketRow(Base):
    """Which job first decoded a stored packet, whose own record never changes."""

    __tablename__ = "decoded_packet"
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    job_id: Mapped[str] = mapped_column(String(36), nullable=False)
    channel_id: Mapped[str] = mapped_column(String(120), nullable=False)
    key_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    packet_type: Mapped[str] = mapped_column(String(120), nullable=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
