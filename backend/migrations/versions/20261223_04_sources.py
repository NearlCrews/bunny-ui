"""Revisioned MQTT configuration, sealed secrets, and source ownership metadata."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261223_04"
down_revision = "20261223_03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_committed_work_pending",
        "committed_work",
        ["created_at", "id"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )
    op.add_column(
        "runtime_state",
        sa.Column("fixture_mode", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.execute(
        "UPDATE runtime_state SET fixture_mode = EXISTS "
        "(SELECT 1 FROM source_projection WHERE id LIKE 'fixture-%')"
    )
    op.create_table(
        "network_config",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("protocol", sa.String(20), nullable=False),
    )
    op.create_table(
        "mqtt_source_config",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("network_id", sa.String(120), sa.ForeignKey("network_config.id"), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("client_id", sa.String(120), nullable=False, unique=True),
        sa.Column("settings", JSONB(), nullable=False),
        sa.Column("secret_key_id", sa.String(64)),
        sa.Column("secret_ciphertext", sa.LargeBinary()),
    )
    op.create_table(
        "channel_config",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("network_id", sa.String(120), sa.ForeignKey("network_config.id"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("mode", sa.String(20), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("secret_key_id", sa.String(64), nullable=False),
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=False),
    )
    op.create_table(
        "source_generation",
        sa.Column("source_id", sa.String(120), primary_key=True),
        sa.Column("generation", sa.BigInteger(), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "source_health_projection",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("generation", sa.BigInteger(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "source_coverage",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True), nullable=False),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("note", sa.String(120), nullable=False),
        sa.Column("dropped_count", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_index("ix_source_coverage_source_id", "source_coverage", ["source_id"])
    op.create_table(
        "node_identity_projection",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("native_id", sa.BigInteger(), nullable=False),
        sa.Column("public_key", sa.LargeBinary()),
        sa.Column("identity_state", sa.String(40), nullable=False),
        sa.Column("notes", JSONB(), nullable=False),
        sa.Column("metadata_at", sa.DateTime(timezone=True)),
        sa.Column("metrics", JSONB(), nullable=False),
    )
    op.create_index(
        "ix_node_identity_projection_network_id", "node_identity_projection", ["network_id"]
    )
    op.create_table(
        "source_request",
        sa.Column("id", sa.String(200), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "position_override_removal",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("node_id", sa.String(120), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index(
        "ix_position_override_removal_node_id", "position_override_removal", ["node_id"]
    )
    op.create_table(
        "source_check",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column(
            "source_id", sa.String(120), sa.ForeignKey("mqtt_source_config.id"), nullable=False
        ),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_by", sa.String(120)),
        sa.Column("result", JSONB(), nullable=False),
    )


def downgrade() -> None:
    op.drop_index("ix_committed_work_pending", table_name="committed_work")
    for name in (
        "source_check",
        "position_override_removal",
        "source_request",
        "node_identity_projection",
        "source_health_projection",
        "source_coverage",
        "source_generation",
        "channel_config",
        "mqtt_source_config",
        "network_config",
    ):
        op.drop_table(name)
    op.drop_column("runtime_state", "fixture_mode")
