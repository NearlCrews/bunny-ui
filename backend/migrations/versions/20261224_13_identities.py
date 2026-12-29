"""Add reviewed identity keys and reversible groups without rewriting observations."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261224_13"
down_revision = "20261224_12"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "identity_trust",
        sa.Column("node_id", sa.String(120), sa.ForeignKey("node_projection.id"), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("state", JSONB(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 1", name="ck_identity_trust_revision"),
    )
    op.create_table(
        "identity_key_history",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("node_id", sa.String(120), sa.ForeignKey("node_projection.id"), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("action", sa.String(40), nullable=False),
        sa.Column("public_key", sa.LargeBinary()),
        sa.Column("trust", sa.String(32), nullable=False),
        sa.Column("conflict", sa.Boolean(), nullable=False),
    )
    op.create_index("ix_identity_key_history_node_id", "identity_key_history", ["node_id", "id"])
    op.create_table(
        "identity_link_group",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("protocol", sa.String(20), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("revision >= 1", name="ck_identity_link_revision"),
    )
    op.create_table(
        "identity_link_member",
        sa.Column(
            "group_id", sa.String(36), sa.ForeignKey("identity_link_group.id"), primary_key=True
        ),
        sa.Column("node_id", sa.String(120), sa.ForeignKey("node_projection.id"), primary_key=True),
    )


def downgrade() -> None:
    for table in (
        "identity_link_member",
        "identity_link_group",
        "identity_key_history",
        "identity_trust",
    ):
        op.drop_table(table)
