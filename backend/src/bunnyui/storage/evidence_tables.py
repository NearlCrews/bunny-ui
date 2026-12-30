"""Narrow evidence facts that workspace queries and rollups share.

Every row is derived from fixture replay records or from observation history, and only
the projector or a rebuild writes it. Facts hold metadata alone: never a message body, a
key, ciphertext, or a raw frame. No foreign key points into history, whose daily
partitions expire.

Labels that a protocol adapter chooses use Text, so that a long one cannot fail here
after history has already accepted it.
"""

from datetime import datetime

from bunnyui.storage.models import Base
from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    Index,
    Integer,
    String,
    Text,
    column,
    table,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

# The interpretation that produced the stored facts. Increase it when a derivation rule
# changes, and the next migration run derives every fact again.
EVIDENCE_VERSION = 2
# This range contains an instant exactly when reportable copies lie on both sides of it.
# Queries must repeat the literal expression for the planner to match the index.
REPORT_SPAN = "tstzrange(first_report_at, last_report_at, '(]')"
HAS_REPORT = "first_report_at IS NOT NULL"

# A read-only view of the chosen copies, without access to logical_packet.
TRACEROUTE_RECEIPTS = table(
    "traceroute_receipt",
    column("packet", String(36)),
    column("forward_receipt", Text),
    column("reverse_receipt", Text),
)


class PacketFact(Base):
    """One logical packet, and the receive times of its first and last reportable copies.

    A fixture packet has no report times, because its links are authored, not derived.
    """

    __tablename__ = "packet_fact"
    __table_args__ = (
        Index("ix_packet_fact_sender", "sender"),
        Index(
            "ix_packet_fact_report_span",
            text(REPORT_SPAN),
            postgresql_using="gist",
            postgresql_where=text(HAS_REPORT),
        ),
    )
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    sender: Mapped[str] = mapped_column(String(120), nullable=False)
    destination: Mapped[str | None] = mapped_column(String(120))
    packet_id: Mapped[int | None] = mapped_column(BigInteger)
    packet_type: Mapped[str] = mapped_column(Text, nullable=False)
    provenance: Mapped[str] = mapped_column(Text, nullable=False)
    fixture: Mapped[bool] = mapped_column(Boolean, nullable=False)
    first_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ReceptionFact(Base):
    """One stored copy of a packet, counted or excluded."""

    __tablename__ = "reception_fact"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    packet: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    receiver: Mapped[str | None] = mapped_column(String(120))
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    connection: Mapped[str] = mapped_column(Text, nullable=False)
    ingest_class: Mapped[str] = mapped_column(Text, nullable=False)
    decode_state: Mapped[str] = mapped_column(Text, nullable=False)
    authenticity: Mapped[str] = mapped_column(Text, nullable=False)
    via_mqtt: Mapped[bool] = mapped_column(Boolean, nullable=False)
    rssi_dbm: Mapped[float | None] = mapped_column(Float)
    snr_db: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    counts_as_traffic: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # False for a copy that another node cached and sent again.
    updates_sender_last_heard: Mapped[bool] = mapped_column(Boolean, nullable=False)
    fixture: Mapped[bool] = mapped_column(Boolean, nullable=False)


class LinkFact(Base):
    """One link sample, derived from every reportable copy of its packet.

    A query whose range separates those copies must derive the sample again from the
    copies inside the range. `query_edge_evidence` does that.
    """

    __tablename__ = "link_fact"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    # Unset for fixture links, which no stored packet supports.
    packet: Mapped[str | None] = mapped_column(String(120), index=True)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    transmitter: Mapped[str] = mapped_column(String(120), nullable=False)
    receiver: Mapped[str] = mapped_column(String(120), nullable=False)
    reporter: Mapped[str] = mapped_column(String(120), nullable=False)
    source_id: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    snr_db: Mapped[float | None] = mapped_column(Float)
    # Known only when the sample is itself a reception. A report never supplies one.
    rssi_dbm: Mapped[float | None] = mapped_column(Float)
    provenance: Mapped[str] = mapped_column(Text, nullable=False)
    connection: Mapped[str] = mapped_column(Text, nullable=False)
    report_interval_seconds: Mapped[int | None] = mapped_column(BigInteger)
    # Each element is one {"source", "connection"} pair, so that a filter on both can
    # match only a delivery that had both.
    delivery_pairs: Mapped[list[dict[str, str]]] = mapped_column(JSONB, nullable=False)
    protocol: Mapped[str] = mapped_column(String(20), nullable=False)
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    fixture: Mapped[bool] = mapped_column(Boolean, nullable=False)


class TelemetryFact(Base):
    """One metric in one stored copy, with that copy's receive time and classification.

    `receipt_id` is also the ID of the copy's reception fact, which holds its ingest class
    and its source.
    """

    __tablename__ = "telemetry_fact"
    id: Mapped[str] = mapped_column(String(120), primary_key=True)
    packet: Mapped[str | None] = mapped_column(String(120), index=True)
    receipt_id: Mapped[str] = mapped_column(String(120), nullable=False)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    network_id: Mapped[str] = mapped_column(String(120), nullable=False)
    node_id: Mapped[str] = mapped_column(String(120), nullable=False)
    metric: Mapped[str] = mapped_column(Text, nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    unit: Mapped[str] = mapped_column(Text, nullable=False)
    fixture: Mapped[bool] = mapped_column(Boolean, nullable=False)
    counts_as_traffic: Mapped[bool] = mapped_column(Boolean, nullable=False)


class EvidenceState(Base):
    """Which interpretation the facts follow, and how far an unfinished rebuild has come."""

    __tablename__ = "evidence_state"
    __table_args__ = (CheckConstraint("id = 1"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    ready: Mapped[bool] = mapped_column(Boolean, nullable=False)
    stage: Mapped[str] = mapped_column(String(30), nullable=False)
    # The last ID that the current stage finished, or an empty string before its first.
    cursor: Mapped[str] = mapped_column(String(120), nullable=False)
