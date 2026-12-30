"""Index the recent dispatches used by the movement feed and rule wake-up hint."""

import sqlalchemy as sa
from alembic import op

revision = "20261230_28"
down_revision = "20261230_27"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "ix_radio_command_dispatch_time",
        "radio_command",
        ["dispatched_at", "sequence"],
        postgresql_where=sa.text("dispatched_at IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_index("ix_radio_command_dispatch_time", table_name="radio_command")
