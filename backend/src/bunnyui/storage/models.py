"""Foundation persistence models; only the projector mutates visible projections."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, validates

NODE_NAME_LIMIT = 120
# Full case folding turns one character into at most three.
NODE_NAME_FOLD_LIMIT = 3 * NODE_NAME_LIMIT


class Base(DeclarativeBase):
    pass


class RuntimeState(Base):
    __tablename__ = "runtime_state"
    __table_args__ = (
        CheckConstraint("id = 1"),
        CheckConstraint("sequence >= 0"),
        CheckConstraint("messages_sequence >= 0", name="ck_runtime_state_messages_sequence"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    epoch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    sequence: Mapped[int] = mapped_column(BigInteger, nullable=False)
    messages_sequence: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    retained_from: Mapped[int] = mapped_column(BigInteger, nullable=False)
    transmissions_paused: Mapped[bool] = mapped_column(Boolean, nullable=False)
    fixture_mode: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class CommittedWork(Base):
    __tablename__ = "committed_work"
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    idempotency_key: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index(
    "ix_committed_work_pending",
    CommittedWork.created_at,
    CommittedWork.id,
    postgresql_where=CommittedWork.processed_at.is_(None),
)


class SourceProjection(Base):
    __tablename__ = "source_projection"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    state: Mapped[str] = mapped_column(String(30), nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(JSONB, nullable=False)


class NodeProjection(Base):
    __tablename__ = "node_projection"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(NODE_NAME_LIMIT), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[str] = mapped_column(ForeignKey("source_projection.id"), nullable=False)
    watched: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # Python's case folding of the name. SQL lower() gives other answers for some names.
    name_fold: Mapped[str] = mapped_column(String(NODE_NAME_FOLD_LIMIT), nullable=False)

    @validates("name")
    def fold_name(self, _key: str, value: object) -> str:
        """Keep the searchable name equal to the assigned one, whoever assigns it."""
        if not isinstance(value, str):
            # The projector sets aside work that raises this error instead of retrying it.
            raise TypeError("a node name must be text")
        self.name_fold = value.casefold()
        return value


class LinkProjection(Base):
    __tablename__ = "link_projection"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    transmitter: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), nullable=False)
    receiver: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), nullable=False)
    reporter: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), nullable=False)
    source_id: Mapped[str] = mapped_column(ForeignKey("source_projection.id"), nullable=False)
    evidence: Mapped[str] = mapped_column(String(60), nullable=False)
    snr_db: Mapped[float | None] = mapped_column(Float)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class UIEvent(Base):
    __tablename__ = "ui_event"
    epoch: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    sequence: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    permission_scope: Mapped[str] = mapped_column(String(40), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    payload: Mapped[dict[str, str | bool | int]] = mapped_column(JSONB, nullable=False)
