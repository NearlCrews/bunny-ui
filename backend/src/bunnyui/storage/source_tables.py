"""Revisioned source configuration and encrypted credential persistence."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column


class NetworkRow(Base):
    __tablename__ = "network_config"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)


class SourceConfigurationRow(Base):
    __tablename__ = "source_configuration"
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="mqtt", server_default="mqtt"
    )
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    network_id: Mapped[str] = mapped_column(ForeignKey("network_config.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    client_id: Mapped[str] = mapped_column(String(120), nullable=False, unique=True)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    secret_key_id: Mapped[str | None] = mapped_column(String(64))
    # Only the connectors account can read this, so no other query may load it.
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)


class ChannelRow(Base):
    __tablename__ = "channel_config"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    network_id: Mapped[str] = mapped_column(ForeignKey("network_config.id"), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mode: Mapped[str] = mapped_column(String(20), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    secret_key_id: Mapped[str] = mapped_column(String(64), nullable=False)
    secret_ciphertext: Mapped[bytes] = mapped_column(LargeBinary, nullable=False, deferred=True)


class SourceGenerationRow(Base):
    __tablename__ = "source_generation"
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    generation: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceHealthRow(Base):
    __tablename__ = "source_health_projection"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceCoverageRow(Base):
    __tablename__ = "source_coverage"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(
        String(20), nullable=False, default="timeline", server_default="timeline"
    )
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    until: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    note: Mapped[str] = mapped_column(String(120), nullable=False)
    dropped_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class SourceSettingsRow(Base):
    """The radio of a source and its settings, from the time at which it first reported them.

    Only a change adds a row. `settings` is the name of the preset, which custom settings do
    not have. `settings_key` differs between any two configurations that change a link, and
    None means unknown. Neither the key nor the radio appears in a result.
    """

    __tablename__ = "source_settings_history"
    source_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    since: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    radio_id: Mapped[str | None] = mapped_column(String(80))
    settings: Mapped[str | None] = mapped_column(String(40))
    settings_key: Mapped[str | None] = mapped_column(String(64))


class NodeIdentityRow(Base):
    __tablename__ = "node_identity_projection"
    __table_args__ = (
        CheckConstraint(
            "(protocol = 'meshtastic' AND native_id IS NOT NULL AND native_key IS NULL) OR "
            "(protocol = 'meshcore' AND native_id IS NULL AND native_key IS NOT NULL)",
            name="ck_node_identity_projection_protocol_identity",
        ),
    )
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    protocol: Mapped[str] = mapped_column(
        String(20), nullable=False, default="meshtastic", server_default="meshtastic"
    )
    # A Meshtastic node number, or a MeshCore full public key. Never both.
    native_id: Mapped[int | None] = mapped_column(BigInteger)
    native_key: Mapped[str | None] = mapped_column(String(64))
    public_key: Mapped[bytes | None] = mapped_column(LargeBinary)
    identity_state: Mapped[str] = mapped_column(String(40), nullable=False)
    notes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    metadata_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Receive time of the claim behind the current name. Unset for fallback names.
    name_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    metrics: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)


class RequestRow(Base):
    __tablename__ = "source_request"
    id: Mapped[str] = mapped_column(String(200), primary_key=True)
    fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class PositionRemovalRow(Base):
    __tablename__ = "position_override_removal"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SourceCheckRow(Base):
    __tablename__ = "source_check"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    source_id: Mapped[str] = mapped_column(ForeignKey("source_configuration.id"), nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    claimed_by: Mapped[str | None] = mapped_column(String(120))
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
