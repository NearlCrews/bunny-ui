"""Durable MQTT receipts, daily observation partitions, and cross-day identity."""

from datetime import UTC, datetime, timedelta

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261223_05"
down_revision = "20261223_04"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "ingestion_receipt",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("receipt_id", sa.String(120), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("origin_generation", sa.BigInteger(), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingest_class", sa.String(30), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("projected_at", sa.DateTime(timezone=True)),
        sa.Column("drop_reason", sa.String(60)),
        sa.UniqueConstraint("source_id", "receipt_id"),
    )
    op.create_table(
        "observation_history",
        sa.Column("received_at", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("receipt_id", sa.String(36), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("native_sender", sa.BigInteger()),
        sa.Column("packet_id", sa.BigInteger(), nullable=False),
        sa.Column("logical_id", sa.String(36), nullable=False),
        sa.Column("counts_as_traffic", sa.Boolean(), nullable=False),
        sa.Column("possible_replay", sa.Boolean(), nullable=False),
        sa.Column("notes", JSONB(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        postgresql_partition_by="RANGE (received_at)",
    )
    op.create_index(
        "ix_observation_packet_identity",
        "observation_history",
        ["network_id", "native_sender", "packet_id", "received_at"],
    )
    op.create_index("ix_observation_logical_packet", "observation_history", ["logical_id"])
    op.create_table(
        "logical_packet",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_table(
        "packet_key",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("native_sender", sa.BigInteger(), nullable=False),
        sa.Column("packet_id", sa.BigInteger(), nullable=False),
        sa.Column("first_received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("fingerprints", JSONB(), nullable=False),
    )
    op.create_index(
        "ix_packet_key_identity",
        "packet_key",
        ["network_id", "native_sender", "packet_id", "first_received_at"],
    )
    op.create_index("ix_packet_key_expiry", "packet_key", ["expires_at"])
    day = datetime.now(UTC).date()
    for offset in range(7):
        start = day + timedelta(days=offset)
        stop = start + timedelta(days=1)
        op.get_bind().exec_driver_sql(
            f"CREATE TABLE observation_history_{start:%Y%m%d} PARTITION OF observation_history "
            f"FOR VALUES FROM ('{start.isoformat()} 00:00:00+00') "
            f"TO ('{stop.isoformat()} 00:00:00+00')"
        )


def downgrade() -> None:
    for name in ("packet_key", "logical_packet", "observation_history", "ingestion_receipt"):
        op.drop_table(name)
