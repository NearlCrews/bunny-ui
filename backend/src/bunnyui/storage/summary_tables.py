"""Saved schedules, their periods, and the requests prepared for the model sender."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

_TIME = DateTime(timezone=True)


class SummarySettingsRow(Base):
    __tablename__ = "summary_settings"
    __table_args__ = (CheckConstraint("id = 1 AND month_limit >= 0", name="ck_summary_settings"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    month_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)


class SummarySharingRow(Base):
    """Half-open consent windows for a channel or a network's direct messages."""

    __tablename__ = "summary_sharing"
    __table_args__ = (
        CheckConstraint("kind IN ('channel', 'direct')", name="ck_summary_sharing_kind"),
        CheckConstraint("ended_at >= started_at", name="ck_summary_sharing_window"),
        UniqueConstraint("kind", "target", "revision", name="uq_summary_sharing_revision"),
        Index(
            "uq_summary_sharing_active",
            "kind",
            "target",
            unique=True,
            postgresql_where=text("ended_at IS NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    target: Mapped[str] = mapped_column(String(120), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(_TIME)


class SummaryScheduleRow(Base):
    __tablename__ = "summary_schedule"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    owner: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    next_at: Mapped[datetime | None] = mapped_column(_TIME, index=True)
    reached_at: Mapped[datetime | None] = mapped_column(_TIME)
    sequences: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    stopped_because: Mapped[str | None] = mapped_column(String(60))
    failures: Mapped[int] = mapped_column(Integer, nullable=False)


class SummaryRunRow(Base):
    __tablename__ = "summary_run"
    __table_args__ = (
        UniqueConstraint("schedule_id", "scheduled_at", name="uq_summary_run_occurrence"),
        CheckConstraint("since < until", name="ck_summary_run_period"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    schedule_id: Mapped[str] = mapped_column(
        ForeignKey("summary_schedule.id", ondelete="CASCADE"), nullable=False, index=True
    )
    schedule_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    scheduled_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    since: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    until: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    code: Mapped[str | None] = mapped_column(String(60))
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    access_until: Mapped[datetime | None] = mapped_column(_TIME)
    deadline_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    covered: Mapped[int] = mapped_column(Integer, nullable=False)
    not_stored: Mapped[int] = mapped_column(Integer, nullable=False)
    too_many: Mapped[int] = mapped_column(Integer, nullable=False)
    unsafe: Mapped[int] = mapped_column(Integer, nullable=False)
    sequences: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIME, nullable=False, index=True)
    finished_at: Mapped[datetime | None] = mapped_column(_TIME)
    expires_at: Mapped[datetime] = mapped_column(_TIME, nullable=False, index=True)


class SummaryRequestRow(Base):
    __tablename__ = "summary_request"
    run_id: Mapped[str] = mapped_column(
        ForeignKey("summary_run.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    worst_case: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost: Mapped[int | None] = mapped_column(BigInteger)
    code: Mapped[str | None] = mapped_column(String(60))
    reply: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    sent_at: Mapped[datetime | None] = mapped_column(_TIME)


class SummaryMessageRow(Base):
    """A message label in one request, kept until the covered text is removed."""

    __tablename__ = "summary_message"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "request_number"],
            ["summary_request.run_id", "summary_request.number"],
            ondelete="CASCADE",
        ),
    )
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    request_number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    position: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    message_id: Mapped[str] = mapped_column(
        ForeignKey("message_text.message_id", deferrable=True, initially="DEFERRED"),
        nullable=False,
        index=True,
    )
