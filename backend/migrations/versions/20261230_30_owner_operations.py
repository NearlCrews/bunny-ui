"""Expose current management authority without exposing authentication credentials."""

from alembic import op

revision = "20261230_30"
down_revision = "20261230_29"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE VIEW owner_management_actor WITH (security_barrier=true) AS
        SELECT 'session:' || id AS actor FROM auth_session
          WHERE revoked_at IS NULL AND expires_at > statement_timestamp()
            AND last_seen_at > statement_timestamp() - INTERVAL '30 days'
        UNION ALL
        SELECT 'credential:' || id AS actor FROM auth_credential
          WHERE revoked_at IS NULL AND (expires_at IS NULL OR expires_at > statement_timestamp())
            AND scopes @> '["admin","radio:command"]'::jsonb
    """)
    op.execute("""
        CREATE INDEX ix_owner_operation_target ON radio_command (target_id, sequence DESC)
        WHERE operation IN ('owner_read','owner_rename')
    """)


def downgrade() -> None:
    # The previous application decodes every row as a diagnostic or message command.
    # Preserve its ability to read the queue, as well as the owner's retained receipts.
    op.execute("LOCK TABLE radio_command IN SHARE MODE")
    retained = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM radio_command WHERE operation IN ('owner_read','owner_rename') LIMIT 1"
        )
        .first()
    )
    if retained is not None:
        raise RuntimeError("Cannot downgrade while the queue retains radio management operations.")
    op.drop_index("ix_owner_operation_target", table_name="radio_command")
    op.execute("DROP VIEW owner_management_actor")
