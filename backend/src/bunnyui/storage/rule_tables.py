"""Rules, their immutable versions, their input, and their run history.

Run history copies every fact that it shows, because nodes, packets, and commands can all
expire first. No table here holds a message body except `rule_message_input`, whose rows
exist only until one evaluation and never enter a backup.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from bunnyui.domain.rule_limits import DEFAULT_BUDGETS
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
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column

TABLE_NAMES = (
    "rule",
    "rule_version",
    "rule_run",
    "rule_attempt",
    "rule_cooldown",
    "rule_subject",
    "rule_signal",
    "rule_message_input",
    "rule_notification",
    "rule_runtime",
    "node_heard",
    "neighbor_pair",
)
RETRY_CANCELED = "retry_canceled"


def _time(*, required: bool = True) -> Any:
    return mapped_column(DateTime(timezone=True), nullable=not required)


class RuleRow(Base):
    """One rule. The draft is what the owner edits, and `active_version` is what runs."""

    __tablename__ = "rule"
    __table_args__ = (
        CheckConstraint("status IN ('disabled', 'enabled', 'paused')", name="ck_rule_status"),
        CheckConstraint(
            "(status = 'disabled') = (active_version IS NULL)", name="ck_rule_active_version"
        ),
        Index(
            "ix_rule_active",
            "network_id",
            "trigger_kind",
            postgresql_where=text("status='enabled'"),
        ),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    # Which default alert this rule is. Only BunnyUI creates one.
    alert: Mapped[str | None] = mapped_column(String(20))
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    latest_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    active_version: Mapped[int | None] = mapped_column(Integer)
    # Copied from the active version, so that ingestion can find interested rules quickly.
    network_id: Mapped[str | None] = mapped_column(String(120))
    trigger_kind: Mapped[str | None] = mapped_column(String(40))
    reads_text: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The next occurrence of a schedule.
    next_run_at: Mapped[datetime | None] = _time(required=False)
    # When a trigger that watches state last looked, and since when its sources collect
    # without a break. Both start again after the engine was stopped.
    checked_at: Mapped[datetime | None] = _time(required=False)
    collecting_since: Mapped[datetime | None] = _time(required=False)
    # Evaluations whose conditions did not match. They have no run record of their own.
    unmatched: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    unmatched_at: Mapped[datetime | None] = _time(required=False)
    unmatched_reason: Mapped[str | None] = mapped_column(String(60))
    # Run records in the current hour. Later ones increase the count of one summary record.
    window_at: Mapped[datetime | None] = _time(required=False)
    window_runs: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    window_summary: Mapped[str | None] = mapped_column(String(80))
    created_at: Mapped[datetime] = _time()
    updated_at: Mapped[datetime] = _time()
    updated_by: Mapped[str] = mapped_column(String(80), nullable=False)


class RuleVersionRow(Base):
    """The exact definition that an owner enabled. It never changes."""

    __tablename__ = "rule_version"
    rule_id: Mapped[str] = mapped_column(
        ForeignKey("rule.id", ondelete="CASCADE"), primary_key=True
    )
    version: Mapped[int] = mapped_column(Integer, primary_key=True)
    definition: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    enabled_at: Mapped[datetime] = _time()
    enabled_by: Mapped[str] = mapped_column(String(80), nullable=False)


class RuleRunRow(Base):
    __tablename__ = "rule_run"
    __table_args__ = (
        UniqueConstraint("sequence", name="uq_rule_run_sequence"),
        UniqueConstraint("rule_id", "event_key", name="uq_rule_run_event"),
        Index("ix_rule_run_rule", "rule_id", "sequence"),
        Index("ix_rule_run_started", "started_at"),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    rule_id: Mapped[str] = mapped_column(ForeignKey("rule.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    trigger_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    event_key: Mapped[str] = mapped_column(String(240), nullable=False)
    occurred_at: Mapped[datetime] = _time()
    started_at: Mapped[datetime] = _time()
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(120))
    next_at: Mapped[datetime | None] = _time(required=False)
    # More than 1 only for a summary of runs that were not recorded one by one.
    repeated: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # Names, receptions, and condition results. Never message text.
    facts: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class RuleAttemptRow(Base):
    """One action of a run. Attempts that sent are also the ledger of the airtime budgets."""

    __tablename__ = "rule_attempt"
    __table_args__ = (
        Index("ix_rule_attempt_run", "run_id", "position"),
        Index("ix_rule_attempt_sent", "at", postgresql_where=text("decision = 'send'")),
        Index(
            "ix_rule_attempt_target",
            "target_id",
            "operation",
            "at",
            postgresql_where=text("decision = 'send'"),
        ),
        Index("ix_rule_attempt_command", "command_id"),
        Index("ix_rule_attempt_retry", "retry_at", postgresql_where=text("retry_at IS NOT NULL")),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    # A deleted rule removes its runs. Its sends must stay in the ledger.
    run_id: Mapped[str | None] = mapped_column(ForeignKey("rule_run.id", ondelete="SET NULL"))
    rule_id: Mapped[str] = mapped_column(String(80), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    action_index: Mapped[int] = mapped_column(Integer, nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    decision: Mapped[str] = mapped_column(String(20), nullable=False)
    reason: Mapped[str | None] = mapped_column(String(120))
    next_at: Mapped[datetime | None] = _time(required=False)
    at: Mapped[datetime] = _time()
    operation: Mapped[str | None] = mapped_column(String(40))
    source_id: Mapped[str | None] = mapped_column(String(120))
    source_name: Mapped[str | None] = mapped_column(String(120))
    physical_id: Mapped[str | None] = mapped_column(String(80))
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(120))
    target_name: Mapped[str | None] = mapped_column(String(120))
    target_native_id: Mapped[str | None] = mapped_column(String(80))
    channel_index: Mapped[int | None] = mapped_column(Integer)
    airtime_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    command_id: Mapped[str | None] = mapped_column(String(80))
    # The final state of the command, copied because the command can expire first.
    # While it is still pending, the reason can record that a stop canceled its retry.
    outcome: Mapped[str | None] = mapped_column(String(20))
    outcome_reason: Mapped[str | None] = mapped_column(String(120))
    retry_at: Mapped[datetime | None] = _time(required=False)


class RuleCooldownRow(Base):
    __tablename__ = "rule_cooldown"
    rule_id: Mapped[str] = mapped_column(
        ForeignKey("rule.id", ondelete="CASCADE"), primary_key=True
    )
    key: Mapped[str] = mapped_column(String(140), primary_key=True)
    until: Mapped[datetime] = _time()


class RuleSubjectRow(Base):
    """What a rule last knew about one node or source whose state it watches.

    `reported` is the status that the rule already acted on, or that it found when it
    started. Only a later change is an event. `summarized` means that only the summary notice
    of the rule tells about this node.
    """

    __tablename__ = "rule_subject"
    rule_id: Mapped[str] = mapped_column(
        ForeignKey("rule.id", ondelete="CASCADE"), primary_key=True
    )
    subject_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    since: Mapped[datetime] = _time()
    reported: Mapped[str] = mapped_column(String(20), nullable=False)
    summarized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class RuleSignalRow(Base):
    """One logical event from ingestion. A processed key stays, so a late copy changes nothing."""

    __tablename__ = "rule_signal"
    __table_args__ = (
        Index(
            "ix_rule_signal_pending",
            "recorded_at",
            postgresql_where=text("processed_at IS NULL"),
        ),
        Index("ix_rule_signal_processed", "processed_at"),
    )
    key: Mapped[str] = mapped_column(String(240), primary_key=True)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    node_id: Mapped[str] = mapped_column(String(120), nullable=False)
    occurred_at: Mapped[datetime] = _time()
    recorded_at: Mapped[datetime] = _time()
    packet_id: Mapped[int | None] = mapped_column(BigInteger)
    mqtt_only: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # How each radio received a message, and the receipts whose text can be read.
    receptions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    processed_at: Mapped[datetime | None] = _time(required=False)


class RuleMessageInputRow(Base):
    """What a radio said about a channel message that history must not keep.

    Admission writes a row only while an enabled rule uses messages of that network, and
    text only while such a rule reads it. The evaluation deletes the row.
    """

    __tablename__ = "rule_message_input"
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    channel_index: Mapped[int] = mapped_column(Integer, nullable=False)
    body: Mapped[str | None] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )


class RuleNotificationRow(Base):
    """One in-app notice. The same open notice counts up instead of repeating."""

    __tablename__ = "rule_notification"
    __table_args__ = (
        Index(
            "uq_rule_notification_open",
            "dedupe_key",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
        ),
        Index("ix_rule_notification_latest", "latest_at"),
    )
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    dedupe_key: Mapped[str] = mapped_column(String(240), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    severity: Mapped[str] = mapped_column(String(20), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    rule_id: Mapped[str | None] = mapped_column(ForeignKey("rule.id", ondelete="CASCADE"))
    rule_name: Mapped[str | None] = mapped_column(String(80))
    run_id: Mapped[str | None] = mapped_column(String(80))
    node_id: Mapped[str | None] = mapped_column(String(120))
    node_name: Mapped[str | None] = mapped_column(String(120))
    # The connection that the notice is about, when it is about no node.
    source_id: Mapped[str | None] = mapped_column(String(120))
    source_name: Mapped[str | None] = mapped_column(String(120))
    first_at: Mapped[datetime] = _time()
    latest_at: Mapped[datetime] = _time()
    count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    closed_at: Mapped[datetime | None] = _time(required=False)
    closed_by: Mapped[str | None] = mapped_column(String(80))


class RuleRuntimeRow(Base):
    """The single state of the engine and the settings that every rule shares."""

    __tablename__ = "rule_runtime"
    __table_args__ = (CheckConstraint("id = 1", name="ck_rule_runtime_single"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    automation_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    source_budget_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_BUDGETS.source_ms
    )
    network_budget_ms: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_BUDGETS.network_ms
    )
    # The restore epoch whose schedules and signals the engine continues.
    epoch: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True))
    # The latest time that the engine accepted, and when it found an earlier clock.
    seen_at: Mapped[datetime | None] = _time(required=False)
    clock_paused_at: Mapped[datetime | None] = _time(required=False)
    ticked_at: Mapped[datetime | None] = _time(required=False)
    dropped_signals: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    # The kinds of default alerts that a person turned off. A new network gets them switched off.
    alerts_off: Mapped[list[str]] = mapped_column(JSONB, nullable=False, default=list)
    # An upgrade added the default alerts switched off, and nobody answered yet.
    alerts_offer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class NodeHeardRow(Base):
    """When any source last received live traffic from a node. Rules read this, not history."""

    __tablename__ = "node_heard"
    __table_args__ = (Index("ix_node_heard_network", "network_id", "heard_at"),)
    node_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    heard_at: Mapped[datetime] = _time()


class NeighborPairRow(Base):
    """Each neighbor that a node ever reported, so that a new one can be recognized."""

    __tablename__ = "neighbor_pair"
    reporter_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    neighbor_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    first_at: Mapped[datetime] = _time()
