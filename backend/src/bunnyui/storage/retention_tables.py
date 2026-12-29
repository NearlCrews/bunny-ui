"""Durable maintenance progress, storage policy, and storage pressure."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column


class MaintenanceStateRow(Base):
    """Floors that only move forward, and the guarantees that other modules have given.

    Records received before `late_floor` are no longer admitted to detail. Nothing before
    `settled_floor` can change. Detail before `detail_floor` is no longer queryable.
    `detail_revision` grows whenever maintenance changes what a detail query can return.
    """

    __tablename__ = "maintenance_state"
    __table_args__ = (CheckConstraint("id = 1", name="ck_maintenance_state_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    late_floor: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_floor: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    detail_floor: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Maintenance publishes no event, so a page token compares this value as well.
    detail_revision: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    # The projector refuses records received before late_floor.
    late_fence_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Admission compares a retry with a compacted receipt's digest.
    digest_retry_active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    seeded_through: Mapped[date | None] = mapped_column(Date)
    # The last history row, in receive order, that the metadata baseline includes.
    baseline_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    baseline_receipt_id: Mapped[str] = mapped_column(String(36), nullable=False)


class MaintenanceTaskRow(Base):
    """The last progress of one task, and why it is waiting."""

    __tablename__ = "maintenance_task"
    name: Mapped[str] = mapped_column(String(40), primary_key=True)
    progressed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    blocked_reason: Mapped[str | None] = mapped_column(String(60))
    blocked_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PartitionRetirementRow(Base):
    __tablename__ = "partition_retirement"
    __table_args__ = (
        CheckConstraint(
            "phase IN ('detaching', 'detached', 'dropped')", name="ck_partition_retirement_phase"
        ),
    )
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    phase: Mapped[str] = mapped_column(String(20), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(60))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class NodeMetadataBaselineRow(Base):
    """What expired history established about one node's name and metrics."""

    __tablename__ = "node_metadata_baseline"
    node_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    name_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metadata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    notes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)


class StoragePolicyRow(Base):
    __tablename__ = "storage_policy"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_storage_policy_singleton"),
        CheckConstraint(
            "limit_bytes >= 1 AND minimum_free_bytes >= 0", name="ck_storage_policy_bytes"
        ),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    limit_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    minimum_free_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)


class StoragePressureRow(Base):
    """The decision in effect, and the last known value of each measurement."""

    __tablename__ = "storage_pressure"
    __table_args__ = (CheckConstraint("id = 1", name="ck_storage_pressure_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stage: Mapped[str] = mapped_column(String(20), nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    database_bytes: Mapped[int | None] = mapped_column(BigInteger)
    wal_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)
    # Measurements that failed at checked_at. Their values above are older.
    unknown_probes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)


class StorageTransitionRow(Base):
    """A durable change of stage and its publication handoff."""

    __tablename__ = "storage_transition"
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    queued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    from_stage: Mapped[str] = mapped_column(String(20), nullable=False)
    to_stage: Mapped[str] = mapped_column(String(20), nullable=False)
    policy_revision: Mapped[int] = mapped_column(Integer, nullable=False)
    stored_bytes: Mapped[int | None] = mapped_column(BigInteger)
    free_bytes: Mapped[int | None] = mapped_column(BigInteger)


class StorageSampleRow(Base):
    """The last complete size measurement of each UTC day, for the growth estimate."""

    __tablename__ = "storage_sample"
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    measured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    stored_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
