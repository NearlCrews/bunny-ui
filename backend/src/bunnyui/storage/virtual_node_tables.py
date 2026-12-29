"""Endpoints for Meshtastic apps, and what the session service last reported about each.

No table here holds a message, a key, or a configuration of the radio.
"""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

TABLE_NAMES = ("virtual_node", "virtual_node_status")
# Serializes endpoint edits and changes to the radio behind an endpoint.
CATALOG_LOCK = 478033288746


class VirtualNodeRow(Base):
    __tablename__ = "virtual_node"
    __table_args__ = (UniqueConstraint("port", name="uq_virtual_node_port"),)
    id: Mapped[str] = mapped_column(String(80), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[str] = mapped_column(
        ForeignKey("source_configuration.id"), nullable=False, index=True
    )
    target_node_id: Mapped[str | None] = mapped_column(String(20))
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    lan: Mapped[bool] = mapped_column(Boolean, nullable=False)
    tailnet: Mapped[bool] = mapped_column(Boolean, nullable=False)
    max_sessions: Mapped[int] = mapped_column(Integer, nullable=False)
    can_send: Mapped[bool] = mapped_column(Boolean, nullable=False)
    administration_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class VirtualNodeStatusRow(Base):
    """Replaced by each report. It names connected addresses, so no backup contains it."""

    __tablename__ = "virtual_node_status"
    id: Mapped[str] = mapped_column(
        ForeignKey("virtual_node.id", ondelete="CASCADE"), primary_key=True
    )
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
