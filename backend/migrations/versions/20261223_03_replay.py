"""Durable, indexed synthetic replay evidence for the unified workspace."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261223_03"
down_revision = "20261223_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "replay_packet",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_table(
        "replay_reception",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("packet", sa.String(120), sa.ForeignKey("replay_packet.id"), nullable=False),
        sa.Column(
            "source_id", sa.String(120), sa.ForeignKey("source_projection.id"), nullable=False
        ),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_index("ix_replay_reception_packet", "replay_reception", ["packet"])
    op.create_index("ix_replay_reception_received_at", "replay_reception", ["received_at"])
    op.create_table(
        "replay_position",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("node", sa.String(120), sa.ForeignKey("node_projection.id"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_index("ix_replay_position_node", "replay_position", ["node"])
    op.create_index("ix_replay_position_observed_at", "replay_position", ["observed_at"])
    op.create_table(
        "replay_link",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
    )
    op.create_index("ix_replay_link_observed_at", "replay_link", ["observed_at"])
    op.create_table(
        "replay_settings",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("payload", JSONB(), nullable=False),
    )


def downgrade() -> None:
    for name in (
        "replay_settings",
        "replay_link",
        "replay_position",
        "replay_reception",
        "replay_packet",
    ):
        op.drop_table(name)
