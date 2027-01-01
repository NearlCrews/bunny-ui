"""Save channel text by default and configure how long it is kept."""

import sqlalchemy as sa
from alembic import op

revision = "20270101_34"
down_revision = "20261231_33"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("conversation", sa.Column("save_text_after", sa.DateTime(timezone=True)))
    op.execute(
        "UPDATE conversation SET store_text = true, save_text_after = statement_timestamp() "
        "WHERE kind = 'channel' AND revision = 0 AND NOT store_text"
    )
    settings = op.create_table(
        "message_retention",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("days", sa.Integer(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("expired_through", sa.DateTime(timezone=True)),
        sa.CheckConstraint("id = 1", name="ck_message_retention_singleton"),
        sa.CheckConstraint("days BETWEEN 1 AND 90", name="ck_message_retention_days"),
        sa.CheckConstraint("revision >= 0", name="ck_message_retention_revision"),
    )
    op.bulk_insert(settings, [{"id": 1, "days": 30, "revision": 0}])


def downgrade() -> None:
    # Older versions cannot honor an outstanding irreversible cutoff or a longer lifetime.
    op.execute("LOCK TABLE message_retention IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM message_retention
                WHERE days <> 30 OR expired_through > statement_timestamp() - interval '720 hours'
            ) THEN
                RAISE EXCEPTION 'Downgrade cannot preserve the configured message text retention';
            END IF;
        END
        $$;
        """
    )
    op.execute("UPDATE conversation SET store_text = false WHERE kind = 'channel' AND revision = 0")
    op.drop_column("conversation", "save_text_after")
    op.drop_table("message_retention")
