"""Add rules, their run history, and the last time that each node was heard.

Existing commands are marked as seen, so enabling a rule cannot react to old outcomes.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "20261224_16"
down_revision = "20261224_15"
branch_labels = None
depends_on = None

ACTIVE = (
    "state IN ('accepted', 'queued', 'dispatched', 'broker_accepted', "
    "'gateway_handled', 'transmitted')"
)


def _time(name: str, *, required: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def _rule_key() -> sa.Column[str]:
    return sa.Column(
        "rule_id", sa.String(80), sa.ForeignKey("rule.id", ondelete="CASCADE"), primary_key=True
    )


def _commands() -> None:
    op.add_column("radio_command", sa.Column("rule_id", sa.String(80)))
    # The first default marks every earlier command. New commands use the second.
    op.add_column(
        "radio_command",
        sa.Column("outcome_seen", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.alter_column("radio_command", "outcome_seen", server_default=sa.text("false"))
    op.create_index(
        "ix_radio_command_rule_active",
        "radio_command",
        ["rule_id"],
        postgresql_where=sa.text(f"rule_id IS NOT NULL AND {ACTIVE}"),
    )
    op.create_index(
        "ix_radio_command_unseen",
        "radio_command",
        ["sequence"],
        postgresql_where=sa.text(f"NOT outcome_seen AND NOT ({ACTIVE})"),
    )
    op.create_table(
        "radio_command_text",
        sa.Column("command_id", sa.String(80), primary_key=True),
        sa.Column("body", sa.String(200), nullable=False),
    )


def _rules() -> None:
    op.create_table(
        "rule",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("origin", sa.String(20), nullable=False),
        sa.Column("draft", JSONB(), nullable=False),
        sa.Column("status", sa.String(20), nullable=False),
        sa.Column("latest_version", sa.Integer(), nullable=False),
        sa.Column("active_version", sa.Integer()),
        sa.Column("network_id", sa.String(120)),
        sa.Column("trigger_kind", sa.String(40)),
        sa.Column("reads_text", sa.Boolean(), nullable=False),
        _time("next_run_at", required=False),
        _time("checked_at", required=False),
        _time("collecting_since", required=False),
        sa.Column("unmatched", sa.BigInteger(), nullable=False),
        _time("unmatched_at", required=False),
        sa.Column("unmatched_reason", sa.String(60)),
        _time("window_at", required=False),
        sa.Column("window_runs", sa.Integer(), nullable=False),
        sa.Column("window_summary", sa.String(80)),
        _time("created_at"),
        _time("updated_at"),
        sa.Column("updated_by", sa.String(80), nullable=False),
        sa.CheckConstraint("status IN ('disabled', 'enabled', 'paused')", name="ck_rule_status"),
        sa.CheckConstraint(
            "(status = 'disabled') = (active_version IS NULL)", name="ck_rule_active_version"
        ),
    )
    op.create_index(
        "ix_rule_active",
        "rule",
        ["network_id", "trigger_kind"],
        postgresql_where=sa.text("status='enabled'"),
    )
    op.create_table(
        "rule_version",
        _rule_key(),
        sa.Column("version", sa.Integer(), primary_key=True),
        sa.Column("definition", JSONB(), nullable=False),
        _time("enabled_at"),
        sa.Column("enabled_by", sa.String(80), nullable=False),
    )
    op.create_table(
        "rule_run",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("sequence", sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column(
            "rule_id", sa.String(80), sa.ForeignKey("rule.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("trigger_kind", sa.String(40), nullable=False),
        sa.Column("event_key", sa.String(240), nullable=False),
        _time("occurred_at"),
        _time("started_at"),
        sa.Column("outcome", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(120)),
        _time("next_at", required=False),
        sa.Column("repeated", sa.Integer(), nullable=False),
        sa.Column("facts", JSONB(), nullable=False),
        sa.UniqueConstraint("sequence", name="uq_rule_run_sequence"),
        sa.UniqueConstraint("rule_id", "event_key", name="uq_rule_run_event"),
    )
    op.create_index("ix_rule_run_rule", "rule_run", ["rule_id", "sequence"])
    op.create_index("ix_rule_run_started", "rule_run", ["started_at"])
    op.create_table(
        "rule_cooldown",
        _rule_key(),
        sa.Column("key", sa.String(140), primary_key=True),
        _time("until"),
    )
    op.create_table(
        "rule_subject",
        _rule_key(),
        sa.Column("subject_id", sa.String(120), primary_key=True),
        sa.Column("status", sa.String(20), nullable=False),
        _time("since"),
        sa.Column("reported", sa.String(20), nullable=False),
    )


def _attempts() -> None:
    op.create_table(
        "rule_attempt",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("run_id", sa.String(80), sa.ForeignKey("rule_run.id", ondelete="SET NULL")),
        sa.Column("rule_id", sa.String(80), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("action_index", sa.Integer(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("decision", sa.String(20), nullable=False),
        sa.Column("reason", sa.String(120)),
        _time("next_at", required=False),
        _time("at"),
        sa.Column("operation", sa.String(40)),
        sa.Column("source_id", sa.String(120)),
        sa.Column("source_name", sa.String(120)),
        sa.Column("physical_id", sa.String(80)),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("target_id", sa.String(120)),
        sa.Column("target_name", sa.String(120)),
        sa.Column("target_native_id", sa.String(80)),
        sa.Column("channel_index", sa.Integer()),
        sa.Column("airtime_ms", sa.Integer(), nullable=False),
        sa.Column("command_id", sa.String(80)),
        sa.Column("outcome", sa.String(20)),
        sa.Column("outcome_reason", sa.String(120)),
        _time("retry_at", required=False),
    )
    op.create_index("ix_rule_attempt_run", "rule_attempt", ["run_id", "position"])
    sent = sa.text("decision = 'send'")
    op.create_index("ix_rule_attempt_sent", "rule_attempt", ["at"], postgresql_where=sent)
    op.create_index(
        "ix_rule_attempt_target",
        "rule_attempt",
        ["target_id", "operation", "at"],
        postgresql_where=sent,
    )
    op.create_index("ix_rule_attempt_command", "rule_attempt", ["command_id"])
    op.create_index(
        "ix_rule_attempt_retry",
        "rule_attempt",
        ["retry_at"],
        postgresql_where=sa.text("retry_at IS NOT NULL"),
    )


def _input() -> None:
    op.create_table(
        "rule_signal",
        sa.Column("key", sa.String(240), primary_key=True),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("network_id", sa.String(120), nullable=False),
        sa.Column("node_id", sa.String(120), nullable=False),
        _time("occurred_at"),
        _time("recorded_at"),
        sa.Column("packet_id", sa.BigInteger()),
        sa.Column("mqtt_only", sa.Boolean(), nullable=False),
        sa.Column("receptions", JSONB(), nullable=False),
        sa.Column("details", JSONB(), nullable=False),
        _time("processed_at", required=False),
    )
    op.create_index(
        "ix_rule_signal_pending",
        "rule_signal",
        ["recorded_at"],
        postgresql_where=sa.text("processed_at IS NULL"),
    )
    op.create_index("ix_rule_signal_processed", "rule_signal", ["processed_at"])
    op.create_table(
        "rule_message_input",
        sa.Column("receipt_id", sa.String(36), primary_key=True),
        sa.Column("channel_index", sa.Integer(), nullable=False),
        sa.Column("body", sa.String(240)),
        _time("created_at"),
    )
    op.create_index("ix_rule_message_input_created_at", "rule_message_input", ["created_at"])


def _shared() -> None:
    op.create_table(
        "rule_notification",
        sa.Column("id", sa.String(80), primary_key=True),
        sa.Column("dedupe_key", sa.String(240), nullable=False),
        sa.Column("kind", sa.String(20), nullable=False),
        sa.Column("severity", sa.String(20), nullable=False),
        sa.Column("title", sa.String(120), nullable=False),
        sa.Column("rule_id", sa.String(80), sa.ForeignKey("rule.id", ondelete="CASCADE")),
        sa.Column("rule_name", sa.String(80)),
        sa.Column("run_id", sa.String(80)),
        sa.Column("node_id", sa.String(120)),
        sa.Column("node_name", sa.String(120)),
        _time("first_at"),
        _time("latest_at"),
        sa.Column("count", sa.Integer(), nullable=False),
        _time("closed_at", required=False),
        sa.Column("closed_by", sa.String(80)),
    )
    op.create_index(
        "uq_rule_notification_open",
        "rule_notification",
        ["dedupe_key"],
        unique=True,
        postgresql_where=sa.text("closed_at IS NULL"),
    )
    op.create_index("ix_rule_notification_latest", "rule_notification", ["latest_at"])
    op.create_table(
        "rule_runtime",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("automation_paused", sa.Boolean(), nullable=False),
        sa.Column("source_budget_ms", sa.Integer(), nullable=False),
        sa.Column("network_budget_ms", sa.Integer(), nullable=False),
        sa.Column("epoch", UUID(as_uuid=True)),
        _time("seen_at", required=False),
        _time("clock_paused_at", required=False),
        _time("ticked_at", required=False),
        sa.Column("dropped_signals", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_rule_runtime_single"),
    )
    op.execute(
        "INSERT INTO rule_runtime (id, revision, automation_paused, source_budget_ms, "
        "network_budget_ms, dropped_signals) VALUES (1, 0, false, 18000, 36000, 0)"
    )


def _known_nodes() -> None:
    """Take earlier traffic into account, so that no known node or neighbor looks new."""
    op.create_table(
        "node_heard",
        sa.Column("node_id", sa.String(120), primary_key=True),
        sa.Column("network_id", sa.String(120), nullable=False),
        _time("heard_at"),
    )
    op.create_index("ix_node_heard_network", "node_heard", ["network_id", "heard_at"])
    op.create_table(
        "neighbor_pair",
        sa.Column("reporter_id", sa.String(120), primary_key=True),
        sa.Column("neighbor_id", sa.String(120), primary_key=True),
        _time("first_at"),
    )
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Reading retained history can outlast the limit meant for interactive statements.
    op.execute("SET LOCAL statement_timeout = 0")
    op.execute(
        "INSERT INTO node_heard (node_id, network_id, heard_at) "
        "SELECT i.id, i.network_id, h.heard_at FROM ("
        "  SELECT network_id, native_sender, max(received_at) AS heard_at "
        "  FROM observation_history WHERE counts_as_traffic AND protocol = 'meshtastic' "
        "  AND native_sender IS NOT NULL GROUP BY network_id, native_sender) AS h "
        "JOIN node_identity_projection AS i "
        "ON i.network_id = h.network_id AND i.native_id = h.native_sender"
    )
    op.execute(
        "INSERT INTO neighbor_pair (reporter_id, neighbor_id, first_at) "
        "SELECT r.id, n.id, min(h.received_at) FROM observation_history AS h "
        "CROSS JOIN LATERAL jsonb_array_elements(h.payload -> 'neighbors' -> 'neighbors') AS e "
        "JOIN node_identity_projection AS r ON r.network_id = h.network_id "
        "  AND r.native_id = (h.payload -> 'neighbors' ->> 'reporter')::bigint "
        "JOIN node_identity_projection AS n ON n.network_id = h.network_id "
        "  AND n.native_id = (e ->> 'native_id')::bigint "
        "WHERE jsonb_typeof(h.payload -> 'neighbors') = 'object' GROUP BY r.id, n.id"
    )
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def upgrade() -> None:
    _commands()
    _rules()
    _attempts()
    _input()
    _shared()
    _known_nodes()


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can add a rule between the check and the change.
    op.execute("LOCK TABLE rule, radio_command IN ACCESS EXCLUSIVE MODE")
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM rule)")):
        raise RuntimeError("saved rules prevent this downgrade; delete them or restore a backup")
    # The earlier release cannot read these commands, and a rule can no longer own them.
    if bind.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM radio_command "
            "WHERE operation IN ('channel_tapback', 'channel_reply'))"
        )
    ):
        raise RuntimeError("stored channel messages prevent this downgrade; restore a backup")
    # The earlier release does not know this work, which only tells open pages to refresh.
    op.execute("DELETE FROM committed_work WHERE kind = 'rules.changed'")
    for table in (
        "neighbor_pair",
        "node_heard",
        "rule_runtime",
        "rule_notification",
        "rule_message_input",
        "rule_signal",
        "rule_attempt",
        "rule_subject",
        "rule_cooldown",
        "rule_run",
        "rule_version",
        "rule",
        "radio_command_text",
    ):
        op.drop_table(table)
    op.drop_index("ix_radio_command_unseen", "radio_command")
    op.drop_index("ix_radio_command_rule_active", "radio_command")
    op.drop_column("radio_command", "outcome_seen")
    op.drop_column("radio_command", "rule_id")
