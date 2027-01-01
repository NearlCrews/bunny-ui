"""Keep whether BunnyUI looks for updates, and which release a person skipped."""

import sqlalchemy as sa
from alembic import op

revision = "20270101_35"
down_revision = "20270101_34"
branch_labels = None
depends_on = None


def upgrade() -> None:
    settings = op.create_table(
        "update_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("check_enabled", sa.Boolean(), nullable=False),
        sa.Column("skipped_version", sa.String(20)),
        sa.CheckConstraint("id = 1", name="ck_update_settings_singleton"),
        sa.CheckConstraint("revision >= 0", name="ck_update_settings_revision"),
    )
    op.bulk_insert(settings, [{"id": 1, "revision": 0, "check_enabled": True}])


def downgrade() -> None:
    op.drop_table("update_settings")
