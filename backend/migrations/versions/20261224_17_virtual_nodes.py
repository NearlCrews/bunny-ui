"""Add endpoints for Meshtastic apps and their reported status."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261224_17"
down_revision = "20261224_16"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "virtual_node",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column(
            "source_id", sa.String(120), sa.ForeignKey("source_configuration.id"), nullable=False
        ),
        sa.Column("target_node_id", sa.String(20)),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("lan", sa.Boolean(), nullable=False),
        sa.Column("tailnet", sa.Boolean(), nullable=False),
        sa.Column("max_sessions", sa.Integer(), nullable=False),
        sa.Column("administration_until", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("port", name="uq_virtual_node_port"),
    )
    op.create_index("ix_virtual_node_source_id", "virtual_node", ["source_id"])
    op.create_table(
        "virtual_node_status",
        sa.Column(
            "id",
            sa.String(80),
            sa.ForeignKey("virtual_node.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can add an endpoint or a command between the check and the change.
    op.execute("LOCK TABLE virtual_node, radio_command IN ACCESS EXCLUSIVE MODE")
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM virtual_node)")):
        raise RuntimeError(
            "saved virtual nodes prevent this downgrade; delete them or restore a backup"
        )
    # The earlier release cannot read a command that an app sent.
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM radio_command "
            "WHERE operation IN ('channel_text', 'direct_text') "
            "OR jsonb_typeof(request -> 'client') = 'object')"
        )
    ):
        raise RuntimeError("stored app commands prevent this downgrade; restore a backup")
    op.drop_table("virtual_node_status")
    op.drop_table("virtual_node")
