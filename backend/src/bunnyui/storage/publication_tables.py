"""Names on the tailnet, their reported state, and the sealed key that adds a device."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

TABLE_NAMES = ("publication", "publication_status", "tailscale_access")


class PublicationRow(Base):
    __tablename__ = "publication"
    __table_args__ = (UniqueConstraint("label", name="uq_publication_label"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    virtual_node_id: Mapped[str] = mapped_column(
        ForeignKey("virtual_node.id"), nullable=False, index=True
    )
    label: Mapped[str] = mapped_column(String(63), nullable=False)
    # Set for the one row that uses the name of the web page and has no device of its own. Only
    # devices of this Tailscale account, which a person confirmed, can connect.
    web_account: Mapped[str | None] = mapped_column(String(255))
    wanted: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # The radio identity that the administrator reviewed for this name.
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    radio_node_id: Mapped[str] = mapped_column(String(20), nullable=False)
    target_node_id: Mapped[str | None] = mapped_column(String(20))
    replaces_id: Mapped[str | None] = mapped_column(
        ForeignKey("publication.id", ondelete="SET NULL"), index=True
    )
    retiring_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Written only after BunnyUI added the device, so it never names a device of someone else.
    device_id: Mapped[str | None] = mapped_column(String(80))
    # The latest revision with which that device was connected. BunnyUI replaces a lost device
    # only for a later revision, so only after a person asked for it.
    device_revision: Mapped[int | None] = mapped_column(Integer)
    # The revision with the latest one-time key. While it is the later one, a device can join, or
    # can have joined unnoticed. Only then does BunnyUI accept another device as its own.
    key_revision: Mapped[int | None] = mapped_column(Integer)
    last_app_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PublicationStatusRow(Base):
    """Two reports with their own times. The full name in it belongs in no backup."""

    __tablename__ = "publication_status"
    id: Mapped[str] = mapped_column(
        ForeignKey("publication.id", ondelete="CASCADE"), primary_key=True
    )
    tailnet: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    tailnet_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    port: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    port_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TailscaleAccessRow(Base):
    """One row. A deleted key leaves the row, so that its revision never repeats."""

    __tablename__ = "tailscale_access"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    secret_key_id: Mapped[str | None] = mapped_column(String(64))
    # Only the connectors account can read this, so no other query may load it.
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
