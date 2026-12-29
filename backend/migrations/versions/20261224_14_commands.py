"""Add durable command ownership and pacing; transmissions remain paused by default."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "20261224_14"
down_revision = "20261224_13"
branch_labels = None
depends_on = None

ACTIVE = sa.text(
    "state IN ('accepted', 'queued', 'dispatched', 'broker_accepted', "
    "'gateway_handled', 'transmitted')"
)


def upgrade() -> None:
    op.create_table(
        "radio_command",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column("epoch", UUID(as_uuid=True), nullable=False),
        sa.Column("request_key", sa.String(200), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(80), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("physical_id", sa.String(80), nullable=False),
        sa.Column("target_id", sa.String(80), nullable=False),
        sa.Column("operation", sa.String(40), nullable=False),
        sa.Column("request", JSONB(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("earliest_send_at", sa.DateTime(timezone=True)),
        sa.Column("reason", sa.String(120)),
        sa.Column("packet_id", sa.BigInteger()),
        sa.Column("dispatch_generation", sa.BigInteger()),
        sa.Column("dispatch_hop_limit", sa.Integer()),
        sa.Column("dispatched_at", sa.DateTime(timezone=True)),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.UniqueConstraint("sequence", name="uq_radio_command_sequence"),
        sa.UniqueConstraint("request_key", name="uq_radio_command_request_key"),
        sa.UniqueConstraint("physical_id", "packet_id", name="uq_radio_command_packet"),
        sa.CheckConstraint(
            "packet_id IS NULL OR packet_id BETWEEN 1 AND 4294967295",
            name="ck_radio_command_packet_id",
        ),
        sa.CheckConstraint(
            "num_nonnulls(packet_id, dispatch_generation, dispatch_hop_limit, dispatched_at) "
            "IN (0, 4)",
            name="ck_radio_command_dispatch",
        ),
        sa.CheckConstraint("jsonb_array_length(evidence) <= 64", name="ck_radio_command_evidence"),
    )
    op.create_index("ix_radio_command_source", "radio_command", ["source_id", "sequence"])
    op.create_index(
        "ix_radio_command_target", "radio_command", ["network_id", "target_id", "sequence"]
    )
    op.create_index(
        "ix_radio_command_source_active",
        "radio_command",
        ["source_id", "sequence"],
        postgresql_where=ACTIVE,
    )
    op.create_index(
        "ix_radio_command_physical_active",
        "radio_command",
        ["physical_id", "sequence"],
        postgresql_where=ACTIVE,
    )
    op.create_table(
        "command_radio_pacing",
        sa.Column("physical_id", sa.String(80), primary_key=True),
        sa.Column("last_send_at", sa.DateTime(timezone=True)),
        sa.Column("last_traceroute_at", sa.DateTime(timezone=True)),
        sa.Column("held_until", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "command_target_pacing",
        sa.Column("target_id", sa.String(80), primary_key=True),
        sa.Column("last_neighbor_request_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "command_control",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("epoch", UUID(as_uuid=True), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_command_control_single"),
        sa.CheckConstraint("revision >= 1", name="ck_command_control_revision"),
    )


def downgrade() -> None:
    for table in (
        "command_control",
        "command_target_pacing",
        "command_radio_pacing",
        "radio_command",
    ):
        op.drop_table(table)
