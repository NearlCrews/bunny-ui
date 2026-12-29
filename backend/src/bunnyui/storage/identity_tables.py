"""Reviewed keys and reversible groups preserve immutable observation identities."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import NODE_NAME_LIMIT, Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column


class IdentityTrustRow(Base):
    __tablename__ = "identity_trust"
    __table_args__ = (CheckConstraint("revision >= 1", name="ck_identity_trust_revision"),)
    node_id: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdentityHistoryRow(Base):
    __tablename__ = "identity_key_history"
    __table_args__ = (Index("ix_identity_key_history_node_id", "node_id", "id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    public_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    trust: Mapped[str] = mapped_column(String(32), nullable=False)
    conflict: Mapped[bool] = mapped_column(Boolean, nullable=False)


class NodeNameRow(Base):
    """A name or a short name that a node reported, now or earlier."""

    __tablename__ = "node_name"
    node_id: Mapped[str] = mapped_column(
        ForeignKey("node_projection.id", ondelete="CASCADE"), primary_key=True
    )
    name: Mapped[str] = mapped_column(String(NODE_NAME_LIMIT), primary_key=True)
    short: Mapped[bool] = mapped_column(Boolean, nullable=False)
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdentityLinkRow(Base):
    __tablename__ = "identity_link_group"
    __table_args__ = (CheckConstraint("revision >= 1", name="ck_identity_link_revision"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class IdentityLinkMemberRow(Base):
    __tablename__ = "identity_link_member"
    group_id: Mapped[str] = mapped_column(ForeignKey("identity_link_group.id"), primary_key=True)
    node_id: Mapped[str] = mapped_column(ForeignKey("node_projection.id"), primary_key=True)
