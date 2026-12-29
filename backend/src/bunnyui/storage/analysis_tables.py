"""Question threads, their runs and requests, the provider settings, and what was spent."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

_TIME = DateTime(timezone=True)


class AnalysisSettingsRow(Base):
    """One row. A deleted key leaves the row, so that its revision never repeats."""

    __tablename__ = "analysis_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    # Amounts are millionths of a US dollar in every table.
    run_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    day_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    month_limit: Mapped[int] = mapped_column(BigInteger, nullable=False)
    # Counts the stored keys, so that a late check cannot describe a newer one.
    key_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    secret_key_id: Mapped[str | None] = mapped_column(String(64))
    # Only the connectors account can read this, so no other query may load it.
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    key_state: Mapped[str] = mapped_column(String(20), nullable=False)
    key_details: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    key_checked_at: Mapped[datetime | None] = mapped_column(_TIME)


class AnalysisThreadRow(Base):
    __tablename__ = "analysis_thread"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    # "owner" for each browser session of the owner, or "credential:id".
    owner: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    created_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(_TIME, nullable=False, index=True)
    # [kind, ID, alias] in the order in which they were given.
    aliases: Mapped[list[list[str]]] = mapped_column(JSONB, nullable=False)


class AnalysisRunRow(Base):
    __tablename__ = "analysis_run"
    __table_args__ = (
        UniqueConstraint("thread_id", "position", name="uq_analysis_run_thread_position"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    thread_id: Mapped[str] = mapped_column(
        ForeignKey("analysis_thread.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # The position of the question that a preview continues, or zero. A newer one ends it.
    follows: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    code: Mapped[str | None] = mapped_column(String(60))
    actor_id: Mapped[str] = mapped_column(String(120), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    asked: Mapped[str] = mapped_column(Text, nullable=False)
    removed: Mapped[int] = mapped_column(Integer, nullable=False)
    scope: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    reserved: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(_TIME)
    deadline_at: Mapped[datetime | None] = mapped_column(_TIME)
    # Until when the caller's access lasts. Unset for a draft, or without an end.
    access_until: Mapped[datetime | None] = mapped_column(_TIME)
    finished_at: Mapped[datetime | None] = mapped_column(_TIME)
    evidence: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    answer: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    problems: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    tool_calls: Mapped[int] = mapped_column(Integer, nullable=False)
    repairs: Mapped[int] = mapped_column(Integer, nullable=False)
    # The app process works on a reply until this time. Later, another one can take over.
    leased_until: Mapped[datetime | None] = mapped_column(_TIME)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)


class AnalysisTurnRow(Base):
    __tablename__ = "analysis_turn"
    run_id: Mapped[str] = mapped_column(
        ForeignKey("analysis_run.id", ondelete="CASCADE"), primary_key=True
    )
    number: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    # The exact text of the request.
    payload: Mapped[str] = mapped_column(Text, nullable=False)
    worst_case: Mapped[int] = mapped_column(BigInteger, nullable=False)
    cost: Mapped[int | None] = mapped_column(BigInteger)
    code: Mapped[str | None] = mapped_column(String(60))
    reply: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    served_by: Mapped[str | None] = mapped_column(String(80))
    generation_id: Mapped[str | None] = mapped_column(String(120))
    sent_at: Mapped[datetime | None] = mapped_column(_TIME)
    answered_at: Mapped[datetime | None] = mapped_column(_TIME)


class AnalysisSpendRow(Base):
    """What a run can cost, and later what it did cost. It outlives a deleted thread."""

    __tablename__ = "analysis_spend"
    __table_args__ = (
        CheckConstraint("(cost IS NULL) = (settled_at IS NULL)", name="ck_analysis_spend_settled"),
        CheckConstraint("purpose IN ('question', 'summary')", name="ck_analysis_spend_purpose"),
    )
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    started_at: Mapped[datetime] = mapped_column(_TIME, nullable=False, index=True)
    model: Mapped[str] = mapped_column(String(80), nullable=False)
    reserved: Mapped[int] = mapped_column(BigInteger, nullable=False)
    purpose: Mapped[str] = mapped_column(String(12), nullable=False, server_default="question")
    # Unset while the run works. The reservation counts until then.
    cost: Mapped[int | None] = mapped_column(BigInteger)
    # A cost belongs to the day and the month in which it became known.
    settled_at: Mapped[datetime | None] = mapped_column(_TIME, index=True)
