"""Exclude tapbacks from unread counts, null empty latest_at, and track message changes."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_33"
down_revision = "20261231_32"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("UPDATE message SET counts_as_unread = false WHERE tapback AND counts_as_unread")
    op.drop_index("ix_message_unread", table_name="message")
    op.create_index(
        "ix_message_unread",
        "message",
        ["conversation_id", "sequence"],
        postgresql_where=sa.text("counts_as_unread AND text_state = 'stored' AND NOT tapback"),
    )
    op.create_index(
        "ix_message_tapbacks",
        "message",
        ["conversation_id", "reply_to", "at", "id"],
        postgresql_where=sa.text("tapback AND reply_to IS NOT NULL"),
    )

    op.add_column(
        "conversation",
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.execute("UPDATE conversation SET created_at = latest_at")
    op.alter_column("conversation", "latest_at", nullable=True)
    op.execute(
        "UPDATE conversation AS c SET latest_at = ("
        "SELECT max(m.at) FROM message AS m WHERE m.conversation_id = c.id AND NOT m.tapback"
        ")"
    )
    op.drop_index("ix_conversation_latest", table_name="conversation")
    op.create_index(
        "ix_conversation_latest",
        "conversation",
        [sa.text("latest_at DESC NULLS LAST"), sa.text("id DESC")],
    )

    op.add_column(
        "runtime_state",
        sa.Column("messages_sequence", sa.BigInteger(), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_runtime_state_messages_sequence", "runtime_state", "messages_sequence >= 0"
    )
    op.execute(
        "UPDATE runtime_state SET messages_sequence = COALESCE(("
        "SELECT MAX(sequence) FROM ui_event "
        "WHERE epoch = runtime_state.epoch AND kind = 'messages.changed'"
        "), 0)"
    )


def downgrade() -> None:
    op.execute("LOCK TABLE conversation, message, runtime_state IN ACCESS EXCLUSIVE MODE")
    op.execute(
        "UPDATE conversation SET latest_at = COALESCE(latest_at, created_at) "
        "WHERE latest_at IS NULL"
    )
    op.drop_index("ix_conversation_latest", table_name="conversation")
    op.create_index("ix_conversation_latest", "conversation", ["latest_at", "id"])
    op.alter_column("conversation", "latest_at", nullable=False)
    op.drop_column("conversation", "created_at")

    op.drop_index("ix_message_tapbacks", table_name="message")
    op.drop_index("ix_message_unread", table_name="message")
    op.create_index(
        "ix_message_unread",
        "message",
        ["conversation_id", "sequence"],
        postgresql_where=sa.text("counts_as_unread AND text_state = 'stored'"),
    )

    op.drop_constraint("ck_runtime_state_messages_sequence", "runtime_state", type_="check")
    op.drop_column("runtime_state", "messages_sequence")
