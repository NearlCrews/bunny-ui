"""Remember which replies to an own message an account has reviewed."""

import sqlalchemy as sa
from alembic import op

revision = "20270101_37"
down_revision = "20270101_34"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "message_read",
        sa.Column("reviewed_sequence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    # Replies from before the upgrade are not news, also in conversations that nobody opened.
    op.execute(
        "INSERT INTO message_read (account_id, conversation_id, sequence) "
        "SELECT account.id, conversation.id, 0 FROM conversation CROSS JOIN "
        "(SELECT 'owner' AS id UNION SELECT account_id FROM message_read) AS account "
        "ON CONFLICT DO NOTHING"
    )
    op.execute(
        "UPDATE message_read "
        "SET reviewed_sequence = (SELECT coalesce(max(sequence), 0) FROM message)"
    )
    op.create_index(
        "ix_message_received",
        "message",
        ["conversation_id", "sequence"],
        postgresql_where=sa.text("counts_as_unread AND NOT tapback"),
    )


def downgrade() -> None:
    op.drop_index("ix_message_received", table_name="message")
    op.drop_column("message_read", "reviewed_sequence")
