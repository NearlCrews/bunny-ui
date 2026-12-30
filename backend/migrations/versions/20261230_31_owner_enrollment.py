"""Require a durable, explicit grant for the independently qualified local name workflow."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_31"
down_revision = "20261230_30"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "owner_enrollment",
        sa.Column("target_id", sa.String(120), primary_key=True),
        sa.Column("epoch", sa.Uuid(), nullable=False),
        sa.Column("revision", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("source_name", sa.String(120), nullable=False),
        sa.Column("source_revision", sa.Integer(), nullable=False),
        sa.Column("profile", sa.String(64), nullable=False),
    )
    # Previous jobs have no enrollment. Close them without authorizing another frame.
    op.execute("""
        UPDATE radio_command AS job SET
            state = CASE WHEN job.state IN ('owner_writing','owner_checking')
                           OR (job.epoch <> installation.epoch AND job.operation = 'owner_rename')
                         THEN 'owner_unknown' ELSE 'owner_rejected' END,
            reason = CASE WHEN job.epoch <> installation.epoch THEN 'installation_restored'
                          ELSE 'owner_enrollment_required' END,
            changed_at = now()
        FROM runtime_state AS installation
        WHERE installation.id = 1 AND operation IN ('owner_read','owner_rename')
          AND state IN ('owner_queued','owner_reading','owner_writing','owner_checking')
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE owner_enrollment IN SHARE MODE")
    if op.get_bind().exec_driver_sql("SELECT 1 FROM owner_enrollment LIMIT 1").first():
        raise RuntimeError("Cannot downgrade while the database retains owner enrollment records.")
    op.drop_table("owner_enrollment")
