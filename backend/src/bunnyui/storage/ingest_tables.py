"""Durable source deliveries and projector-owned packet identity and history."""

import json
from datetime import datetime
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from bunnyui.domain.sources import SourceError
from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    Index,
    SmallInteger,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Mapped, mapped_column


def ingestion_identity(label: str, *parts: str) -> str:
    """Derive a stable row or evidence ID. Saved data depends on this exact salt."""
    return str(uuid5(NAMESPACE_URL, json.dumps(("hoptrellis.ingest.v1", label, *parts))))


class IngestionReceiptRow(Base):
    """One admitted delivery. Its identity stays after its payload is removed.

    A digest beside a payload means that raw bytes were omitted from the payload. The digest
    always describes the observation as it was submitted, so an exact retry still matches.
    """

    __tablename__ = "ingestion_receipt"
    __table_args__ = (
        UniqueConstraint("source_id", "receipt_id"),
        CheckConstraint(
            "payload IS NOT NULL OR payload_digest IS NOT NULL",
            name="ck_ingestion_receipt_content",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    receipt_id: Mapped[str] = mapped_column(String(120), nullable=False)
    generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    origin_generation: Mapped[int] = mapped_column(BigInteger, nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ingest_class: Mapped[str] = mapped_column(String(30), nullable=False)
    # Without none_as_null, an absent payload would be stored as a JSON null.
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))
    projected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    drop_reason: Mapped[str | None] = mapped_column(String(60))
    payload_digest: Mapped[str | None] = mapped_column(String(64))
    retention_state: Mapped[str | None] = mapped_column(String(20))

    @property
    def admitted_payload(self) -> dict[str, Any]:
        """Return the stored observation, or fail with a fixed code when it was removed."""
        if self.payload is None:
            raise SourceError("observation_receipt_unavailable")
        return self.payload


class ObservationHistoryRow(Base):
    __tablename__ = "observation_history"
    __table_args__ = (
        Index(
            "ix_observation_packet_identity",
            "network_id",
            "native_sender",
            "packet_id",
            "received_at",
        ),
        Index("ix_observation_logical_packet", "logical_id"),
        # MeshCore packets have no ID, so their keyed content digest is their identity.
        # Queries must repeat these literal expressions for the planner to match them.
        Index(
            "ix_observation_meshcore_content",
            "network_id",
            text("(payload ->> 'fingerprint_kind')"),
            text("(payload ->> 'fingerprint')"),
            "received_at",
            postgresql_where=text("protocol = 'meshcore'"),
        ),
        # Only adverts name their sender, so this index stays small.
        Index(
            "ix_observation_meshcore_sender",
            "network_id",
            "native_key",
            "received_at",
            postgresql_where=text("native_key IS NOT NULL"),
        ),
        CheckConstraint(
            "(protocol = 'meshtastic' AND native_key IS NULL) OR "
            "(protocol = 'meshcore' AND native_sender IS NULL AND packet_id = 0)",
            name="ck_observation_history_protocol_identity",
        ),
        {"postgresql_partition_by": "RANGE (received_at)"},
    )
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    native_sender: Mapped[int | None] = mapped_column(BigInteger)
    packet_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    logical_id: Mapped[str] = mapped_column(String(36), nullable=False)
    counts_as_traffic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    possible_replay: Mapped[bool] = mapped_column(Boolean, nullable=False)
    notes: Mapped[list[str]] = mapped_column(JSONB, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    protocol: Mapped[str] = mapped_column(
        String(20), nullable=False, default="meshtastic", server_default="meshtastic"
    )
    # The full public key of an established MeshCore sender.
    native_key: Mapped[str | None] = mapped_column(String(64))


def measured_snr(row: ObservationHistoryRow) -> float | None:
    """Return the signal-to-noise ratio of a packet, or none when no radio measured one.

    A Meshtastic packet has no sign for a missing ratio and then says 0. Only a signal
    strength beside it shows that the 0 was measured.
    """
    snr: float | None = row.payload["snr_db"]
    if snr == 0 and row.payload["rssi_dbm"] is None and "snr_presence_implicit" in row.notes:
        return None
    return snr


class LogicalPacketRow(Base):
    __tablename__ = "logical_packet"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class PacketKeyRow(Base):
    __tablename__ = "packet_key"
    __table_args__ = (
        Index(
            "ix_packet_key_identity",
            "network_id",
            "native_sender",
            "packet_id",
            "first_received_at",
        ),
        Index("ix_packet_key_expiry", "expires_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    native_sender: Mapped[int] = mapped_column(BigInteger, nullable=False)
    packet_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    first_received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fingerprints: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)


class PositionCandidateRow(Base):
    """One selectable automatic position, and the position in effect just after it.

    UUID order equals the text order of position IDs, so stored ties break the same
    way as the domain's. Fallback and normal positions form separate series.
    """

    __tablename__ = "position_candidate"
    __table_args__ = (
        Index("ix_position_candidate_as_of", "node_id", "fallback", "received_at", "id"),
    )
    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    effective_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), nullable=False)
    node_id: Mapped[str] = mapped_column(String(120), nullable=False)
    fallback: Mapped[bool] = mapped_column(Boolean, nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    fix_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    precision_bits: Mapped[int | None] = mapped_column(SmallInteger)
    origin: Mapped[str] = mapped_column(String(20), nullable=False)
    ingest_class: Mapped[str] = mapped_column(String(30), nullable=False)
    age_unknown: Mapped[bool] = mapped_column(Boolean, nullable=False)


class CachedReceiptRow(Base):
    """One admitted cached record's place in receive order. Its receipt holds the payload.

    Every record whose value differs from the usable record before it is in history.
    """

    __tablename__ = "cached_receipt"
    # The primary key's order serves every lookup, so the table needs no other index.
    cache_key: Mapped[str] = mapped_column(String(36), primary_key=True)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), primary_key=True)
    order_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    receipt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    value_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    in_history: Mapped[bool] = mapped_column(Boolean, nullable=False)


class CachedSnapshotRow(Base):
    """The last cached record of each kind, as revision 09 remembered it.

    The projector uses `cached_receipt` instead. This table remains so that revision 10
    only adds to the schema, and a downgrade fills it again.
    """

    __tablename__ = "cached_snapshot"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    value_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    receipt_id: Mapped[str] = mapped_column(String(36), nullable=False)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class WorkQuarantineRow(Base):
    """Committed work that no retry can project. The reason never contains its data."""

    __tablename__ = "work_quarantine"
    work_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True)
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    source_id: Mapped[str | None] = mapped_column(String(120))
    reason: Mapped[str] = mapped_column(String(60), nullable=False)
    quarantined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
