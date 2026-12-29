"""Add conversations and messages, with their text in a table of its own."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261225_18"
down_revision = "20261224_17"
branch_labels = None
depends_on = None


def _time(name: str, *, required: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def upgrade() -> None:
    op.create_table(
        "message_policy",
        sa.Column("network_id", sa.String(120), primary_key=True),
        sa.Column("store_direct", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        _time("purged_before", required=False),
    )
    op.create_table(
        "conversation",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("channel", sa.String(120)),
        sa.Column("first_node_id", sa.String(20)),
        sa.Column("second_node_id", sa.String(20)),
        sa.Column("store_text", sa.Boolean(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        _time("purged_before", required=False),
        _time("latest_at"),
        sa.CheckConstraint(
            "(kind = 'channel' AND channel IS NOT NULL AND first_node_id IS NULL "
            "AND second_node_id IS NULL) OR (kind = 'direct' AND channel IS NULL "
            "AND first_node_id IS NOT NULL AND second_node_id IS NOT NULL AND NOT store_text)",
            name="ck_conversation_identity",
        ),
    )
    op.create_index("ix_conversation_latest", "conversation", ["latest_at", "id"])
    op.create_table(
        "message",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("sender_id", sa.String(20), nullable=False),
        sa.Column("packet_id", sa.BigInteger()),
        _time("at"),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("outgoing", sa.Boolean(), nullable=False),
        sa.Column("command_id", sa.String(80)),
        sa.Column("counts_as_unread", sa.Boolean(), nullable=False),
        sa.Column("text_state", sa.String(20), nullable=False),
        sa.Column("fingerprint", sa.String(64)),
        sa.Column("fingerprint_kind", sa.String(120)),
        sa.Column("conflicting", sa.Boolean(), nullable=False),
        sa.Column("reply_to", sa.BigInteger()),
        sa.Column("tapback", sa.Boolean(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        sa.Column("receptions", JSONB(), nullable=False),
        sa.Column("decoded_by", JSONB()),
        sa.UniqueConstraint("sequence", name="uq_message_sequence"),
        sa.UniqueConstraint("command_id", name="uq_message_command"),
        sa.CheckConstraint("jsonb_array_length(receptions) <= 16", name="ck_message_receptions"),
    )
    op.create_index("ix_message_page", "message", ["conversation_id", "at", "id"])
    op.create_index("ix_message_packet", "message", ["network_id", "packet_id", "sender_id"])
    op.create_index("ix_message_age", "message", ["at"])
    op.create_index(
        "ix_message_unread",
        "message",
        ["conversation_id", "sequence"],
        postgresql_where=sa.text("counts_as_unread AND text_state = 'stored'"),
    )
    op.create_table(
        "message_text",
        sa.Column(
            "message_id",
            sa.String(36),
            sa.ForeignKey("message.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("body", sa.String(240), nullable=False),
    )
    op.create_table(
        "message_input",
        sa.Column("receipt_id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), nullable=False),
        sa.Column("body", sa.String(240)),
        sa.Column("reply_to", sa.BigInteger()),
        sa.Column("tapback", sa.Boolean(), nullable=False),
        sa.Column("verified", sa.Boolean(), nullable=False),
        _time("created_at"),
    )
    op.create_index("ix_message_input_conversation_id", "message_input", ["conversation_id"])
    op.create_index("ix_message_input_created_at", "message_input", ["created_at"])
    op.create_table(
        "message_read",
        sa.Column("account_id", sa.String(80), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.String(36),
            sa.ForeignKey("conversation.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("sequence", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "decoding_job",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("channel_id", sa.String(120), nullable=False),
        sa.Column("channel_name", sa.String(120), nullable=False),
        sa.Column("key_revision", sa.Integer(), nullable=False),
        _time("since"),
        _time("until"),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("code", sa.String(80)),
        _time("reached"),
        sa.Column("reached_receipt", sa.String(36), nullable=False),
        sa.Column("examined", sa.BigInteger(), nullable=False),
        sa.Column("decoded", sa.BigInteger(), nullable=False),
        sa.Column("messages", sa.BigInteger(), nullable=False),
        _time("created_at"),
        _time("updated_at"),
        _time("ended_at", required=False),
    )
    op.create_index(
        "uq_decoding_job_running",
        "decoding_job",
        ["channel_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_index("ix_decoding_job_created", "decoding_job", ["created_at"])
    op.create_table(
        "decoded_packet",
        sa.Column("receipt_id", sa.String(36), primary_key=True),
        _time("received_at"),
        sa.Column("job_id", sa.String(36), nullable=False),
        sa.Column("channel_id", sa.String(120), nullable=False),
        sa.Column("key_revision", sa.Integer(), nullable=False),
        sa.Column("packet_type", sa.String(120), nullable=False),
        _time("at"),
    )
    op.create_index("ix_decoded_packet_received_at", "decoded_packet", ["received_at"])


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can store a message or a command between the check and the change.
    op.execute(
        "LOCK TABLE radio_command, message, message_text, message_input IN ACCESS EXCLUSIVE MODE"
    )
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM message_text)")):
        raise RuntimeError(
            "stored message text prevents this downgrade; delete it or restore a backup"
        )
    # The earlier code cannot read a command for a text that no app sent.
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM radio_command "
            "WHERE operation IN ('channel_text', 'direct_text') "
            "AND jsonb_typeof(request -> 'client') IS DISTINCT FROM 'object')"
        )
    ):
        raise RuntimeError(
            "messages that were sent from the browser prevent this downgrade; restore a backup"
        )
    op.execute("DELETE FROM committed_work WHERE kind = 'messages.changed'")
    op.execute(
        "UPDATE source_health_projection SET payload = payload - 'radio_channel_names' "
        "WHERE payload ? 'radio_channel_names'"
    )
    op.execute(
        "UPDATE committed_work SET payload = payload #- '{health,radio_channel_names}' "
        "WHERE payload -> 'health' ? 'radio_channel_names'"
    )
    # The earlier code refuses a stored packet with a value that it does not know.
    for table in ("observation_history", "ingestion_receipt"):
        op.execute(
            f"UPDATE {table} SET payload = payload - 'channel_hash' WHERE payload ? 'channel_hash'"
        )
    for table in (
        "decoded_packet",
        "decoding_job",
        "message_read",
        "message_input",
        "message_text",
        "message",
        "conversation",
        "message_policy",
    ):
        op.drop_table(table)
