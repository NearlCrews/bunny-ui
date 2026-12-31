"""Durable commands, the send times that pace them, and the pause revision.

Commands hold no foreign keys. Their history must outlive a source or network, and a
foreign key would also add row locks outside the repository's lock order.
"""

from datetime import datetime
from typing import Any
from uuid import UUID

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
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
    "radio_command",
    "command_radio_pacing",
    "command_target_pacing",
    "command_control",
    "radio_command_text",
    "owner_enrollment",
)

_ACTIVE = text(
    "state IN ('accepted', 'queued', 'dispatched', 'broker_accepted', "
    "'gateway_handled', 'transmitted')"
)
# The rule engine reads each finished command once.
_RULE_ACTIVE = text(f"rule_id IS NOT NULL AND {_ACTIVE.text}")
_UNSEEN = text(f"NOT outcome_seen AND NOT ({_ACTIVE.text})")


class CommandRow(Base):
    __tablename__ = "radio_command"
    __table_args__ = (
        UniqueConstraint("sequence", name="uq_radio_command_sequence"),
        UniqueConstraint("request_key", name="uq_radio_command_request_key"),
        UniqueConstraint("physical_id", "packet_id", name="uq_radio_command_packet"),
        CheckConstraint(
            "packet_id IS NULL OR packet_id BETWEEN 1 AND 4294967295",
            name="ck_radio_command_packet_id",
        ),
        CheckConstraint(
            "num_nonnulls(packet_id, dispatch_generation, dispatch_hop_limit, dispatched_at) "
            "IN (0, 4)",
            name="ck_radio_command_dispatch",
        ),
        CheckConstraint("jsonb_array_length(evidence) <= 64", name="ck_radio_command_evidence"),
        Index(
            "ix_radio_command_dispatch_time",
            "dispatched_at",
            "sequence",
            postgresql_where=text("dispatched_at IS NOT NULL"),
        ),
        Index(
            "ix_owner_operation_target",
            "target_id",
            text("sequence DESC"),
            postgresql_where=text(
                "operation IN ('owner_read','owner_rename','owner_display_read',"
                "'owner_display_change','owner_remote_read','owner_remote_change',"
                "'owner_preset_read','owner_preset_change','owner_restart_read',"
                "'owner_restart_change')"
            ),
        ),
        Index("ix_radio_command_source", "source_id", "sequence"),
        Index("ix_radio_command_target", "network_id", "target_id", "sequence"),
        Index("ix_radio_command_source_active", "source_id", "sequence", postgresql_where=_ACTIVE),
        Index(
            "ix_radio_command_physical_active", "physical_id", "sequence", postgresql_where=_ACTIVE
        ),
        Index("ix_radio_command_rule_active", "rule_id", postgresql_where=_RULE_ACTIVE),
        Index("ix_radio_command_unseen", "sequence", postgresql_where=_UNSEEN),
    )
    # Audit targets have the same length, so every command can be named in the audit log.
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    # The order of submission, for the queue and for pages.
    sequence: Mapped[int] = mapped_column(BigInteger, Identity(always=True), nullable=False)
    # The restore epoch that accepted the command. No later epoch sends it.
    epoch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    # The scoped request key and fingerprint outlive the shared request row, which
    # maintenance removes after a day.
    request_key: Mapped[str] = mapped_column(String(200), nullable=False)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(80), nullable=False)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    physical_id: Mapped[str] = mapped_column(String(80), nullable=False)
    target_id: Mapped[str] = mapped_column(String(120), nullable=False)
    operation: Mapped[str] = mapped_column(String(40), nullable=False)
    # Never changed after insertion.
    request: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    earliest_send_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reason: Mapped[str | None] = mapped_column(String(120))
    packet_id: Mapped[int | None] = mapped_column(BigInteger)
    dispatch_generation: Mapped[int | None] = mapped_column(BigInteger)
    dispatch_hop_limit: Mapped[int | None] = mapped_column(Integer)
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    # The rule that asked for this command. Every other command is manual.
    rule_id: Mapped[str | None] = mapped_column(String(80))
    outcome_seen: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )


class OwnerEnrollmentRow(Base):
    """One durable opt-in for reads and changes of one setting on this target."""

    __tablename__ = "owner_enrollment"
    target_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    setting: Mapped[str] = mapped_column(String(20), primary_key=True)
    epoch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    revision: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    source_name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    profile: Mapped[str] = mapped_column(String(64), nullable=False)


class CommandTextRow(Base):
    """The text of a waiting channel message. The claim that returns it also deletes it."""

    __tablename__ = "radio_command_text"
    command_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    body: Mapped[str] = mapped_column(String(200), nullable=False)


class CommandRadioPacingRow(Base):
    """The last sends of one physical radio, whichever source, network, or session made them."""

    __tablename__ = "command_radio_pacing"
    physical_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    last_send_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_traceroute_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set after the radio reported an exhausted duty cycle.
    held_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CommandTargetPacingRow(Base):
    """The last neighbor request to one node, whichever radio or network carried it."""

    __tablename__ = "command_target_pacing"
    target_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    last_neighbor_request_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class CommandControlRow(Base):
    """The revision of the pause. `runtime_state.transmissions_paused` holds the pause itself."""

    __tablename__ = "command_control"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_command_control_single"),
        CheckConstraint("revision >= 1", name="ck_command_control_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    # A restore pauses transmissions without a revision, so another epoch is a later revision.
    epoch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
