"""Foundation committed work, projections, and transactional event cursor."""

from uuid import uuid4

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "20261223_01"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "runtime_state",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("epoch", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
        sa.Column("retained_from", sa.BigInteger(), nullable=False),
        sa.Column("transmissions_paused", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.CheckConstraint("id = 1"),
        sa.CheckConstraint("sequence >= 0"),
    )
    op.execute(
        sa.table(
            "runtime_state",
            sa.column("id"),
            sa.column("epoch", postgresql.UUID(as_uuid=True)),
            sa.column("sequence"),
            sa.column("retained_from"),
            sa.column("transmissions_paused"),
        )
        .insert()
        .values(id=1, epoch=uuid4(), sequence=0, retained_from=1, transmissions_paused=True)
    )
    op.create_table(
        "committed_work",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("idempotency_key", sa.String(200), nullable=False, unique=True),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_committed_work_created_at", "committed_work", ["created_at"])
    op.create_table(
        "source_projection",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("protocol", sa.String(20), nullable=False),
        sa.Column("state", sa.String(30), nullable=False),
        sa.Column("capabilities", postgresql.JSONB(), nullable=False),
    )
    op.create_table(
        "node_projection",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("protocol", sa.String(20), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column(
            "source_id", sa.String(120), sa.ForeignKey("source_projection.id"), nullable=False
        ),
        sa.Column("watched", sa.Boolean(), nullable=False),
    )
    op.create_table(
        "link_projection",
        sa.Column("id", sa.String(120), primary_key=True),
        sa.Column(
            "transmitter", sa.String(120), sa.ForeignKey("node_projection.id"), nullable=False
        ),
        sa.Column("receiver", sa.String(120), sa.ForeignKey("node_projection.id"), nullable=False),
        sa.Column("reporter", sa.String(120), sa.ForeignKey("node_projection.id"), nullable=False),
        sa.Column(
            "source_id", sa.String(120), sa.ForeignKey("source_projection.id"), nullable=False
        ),
        sa.Column("evidence", sa.String(60), nullable=False),
        sa.Column("snr_db", sa.Float()),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "ui_event",
        sa.Column("epoch", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("kind", sa.String(60), nullable=False),
        sa.Column("permission_scope", sa.String(40), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
    )


def downgrade() -> None:
    raise RuntimeError("restore the pre-upgrade backup instead of downgrading")
