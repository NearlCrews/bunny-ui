"""Add node names, radio settings, analysis threads and runs, budgets, and weather history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261225_20"
down_revision = "20261225_19"
branch_labels = None
depends_on = None


def _time(name: str, *, required: bool = True, key: bool = False) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required, primary_key=key)


def upgrade() -> None:
    op.create_table(
        "node_name",
        sa.Column(
            "node_id",
            sa.String(120),
            sa.ForeignKey("node_projection.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("name", sa.String(120), primary_key=True),
        sa.Column("short", sa.Boolean(), nullable=False),
        _time("seen_at"),
    )
    # Earlier names are unknown. A later rename must not lose the present one.
    op.execute(
        "INSERT INTO node_name (node_id, name, short, seen_at) "
        "SELECT id, name, false, now() FROM node_projection WHERE name <> ''"
    )
    op.create_table(
        "source_settings_history",
        sa.Column("source_id", sa.String(120), primary_key=True),
        _time("since", key=True),
        sa.Column("radio_id", sa.String(80)),
        sa.Column("settings", sa.String(40)),
        sa.Column("settings_key", sa.String(64)),
    )

    op.create_table(
        "analysis_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("run_limit", sa.BigInteger(), nullable=False),
        sa.Column("day_limit", sa.BigInteger(), nullable=False),
        sa.Column("month_limit", sa.BigInteger(), nullable=False),
        sa.Column("key_revision", sa.Integer(), nullable=False),
        sa.Column("secret_key_id", sa.String(64)),
        sa.Column("secret_ciphertext", sa.LargeBinary()),
        sa.Column("key_state", sa.String(20), nullable=False),
        sa.Column("key_details", JSONB()),
        _time("key_checked_at", required=False),
        sa.CheckConstraint("id = 1", name="ck_analysis_settings_single"),
        sa.CheckConstraint(
            "(secret_key_id IS NULL) = (secret_ciphertext IS NULL)",
            name="ck_analysis_settings_secret",
        ),
        sa.CheckConstraint(
            "0 < run_limit AND run_limit <= day_limit AND day_limit <= month_limit",
            name="ck_analysis_settings_limits",
        ),
    )
    op.create_table(
        "analysis_thread",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner", sa.String(120), nullable=False),
        _time("created_at"),
        _time("updated_at"),
        _time("expires_at"),
        sa.Column("aliases", JSONB(), nullable=False),
    )
    op.create_index("ix_analysis_thread_owner", "analysis_thread", ["owner"])
    op.create_index("ix_analysis_thread_expires_at", "analysis_thread", ["expires_at"])
    op.create_table(
        "analysis_run",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "thread_id",
            sa.String(36),
            sa.ForeignKey("analysis_thread.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("follows", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("code", sa.String(60)),
        sa.Column("actor_id", sa.String(120), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("asked", sa.Text(), nullable=False),
        sa.Column("removed", sa.Integer(), nullable=False),
        sa.Column("scope", JSONB(), nullable=False),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("reserved", sa.BigInteger(), nullable=False),
        _time("created_at"),
        _time("started_at", required=False),
        _time("deadline_at", required=False),
        _time("access_until", required=False),
        _time("finished_at", required=False),
        sa.Column("evidence", JSONB(), nullable=False),
        sa.Column("answer", JSONB()),
        sa.Column("problems", JSONB(), nullable=False),
        sa.Column("tool_calls", sa.Integer(), nullable=False),
        sa.Column("repairs", sa.Integer(), nullable=False),
        _time("leased_until", required=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.UniqueConstraint("thread_id", "position", name="uq_analysis_run_thread_position"),
    )
    op.create_index("ix_analysis_run_state", "analysis_run", ["state"])
    op.create_table(
        "analysis_turn",
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("analysis_run.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("number", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("worst_case", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.BigInteger()),
        sa.Column("code", sa.String(60)),
        sa.Column("reply", JSONB()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("served_by", sa.String(80)),
        sa.Column("generation_id", sa.String(120)),
        _time("sent_at", required=False),
        _time("answered_at", required=False),
    )
    op.create_table(
        "analysis_spend",
        sa.Column("run_id", sa.String(36), primary_key=True),
        _time("started_at"),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("reserved", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.BigInteger()),
        _time("settled_at", required=False),
        sa.CheckConstraint(
            "(cost IS NULL) = (settled_at IS NULL)", name="ck_analysis_spend_settled"
        ),
    )
    op.create_index("ix_analysis_spend_started_at", "analysis_spend", ["started_at"])
    op.create_index("ix_analysis_spend_settled_at", "analysis_spend", ["settled_at"])

    op.create_table(
        "weather_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        # The provider asked for a pause, which holds for every site.
        _time("quiet_until", required=False),
        sa.CheckConstraint("id = 1", name="ck_weather_settings_single"),
    )
    op.create_table(
        "weather_site",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("name", sa.String(60), nullable=False, unique=True),
        sa.Column("latitude", sa.Float(), nullable=False),
        sa.Column("longitude", sa.Float(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        _time("created_at"),
        _time("checked_at", required=False),
        sa.Column("code", sa.String(60)),
        # Only a rounded place can be stored, whatever a caller sends.
        sa.CheckConstraint(
            "round(latitude::numeric, 1) = latitude::numeric "
            "AND round(longitude::numeric, 1) = longitude::numeric",
            name="ck_weather_site_rounded",
        ),
        sa.CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="ck_weather_site_place",
        ),
    )
    op.create_table(
        "weather_batch",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "site_id",
            sa.String(36),
            sa.ForeignKey("weather_site.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("product", sa.String(20), nullable=False),
        sa.Column("provider", sa.String(40), nullable=False),
        sa.Column("model", sa.String(40), nullable=False),
        sa.Column("cell", sa.String(40), nullable=False),
        _time("issued_at", required=False),
        _time("acquired_at"),
        _time("stored_at"),
        _time("since"),
        _time("until"),
        sa.Column("values", JSONB(), nullable=False),
        sa.UniqueConstraint("site_id", "product", "since", name="uq_weather_batch_start"),
        sa.CheckConstraint(
            "(product = 'forecast') = (issued_at IS NOT NULL)", name="ck_weather_batch_issued"
        ),
        sa.CheckConstraint(
            "product IN ('forecast', 'reanalysis')", name="ck_weather_batch_product"
        ),
        sa.CheckConstraint("since < until", name="ck_weather_batch_period"),
    )
    op.create_index("ix_weather_batch_until", "weather_batch", ["until"])
    op.create_table(
        "weather_attempt",
        sa.Column(
            "site_id",
            sa.String(36),
            sa.ForeignKey("weather_site.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("product", sa.String(20), primary_key=True),
        _time("next_at"),
        sa.Column("code", sa.String(60)),
        sa.CheckConstraint(
            "product IN ('forecast', 'reanalysis')", name="ck_weather_attempt_product"
        ),
    )

    # Nobody confirmed these states, so they are unknown and not a stop of the collection.
    # Summaries that can still change are calculated again. The final ones keep their gap.
    op.execute(
        "WITH corrected AS ("
        "UPDATE source_coverage SET state = 'unknown' WHERE state = 'gap' "
        "AND note = 'Collector heartbeat missing; observation coverage is unknown.' "
        "RETURNING since, until) "
        "UPDATE rollup_bucket AS bucket SET revision = revision + 1 "
        "WHERE state = 'open' AND EXISTS (SELECT 1 FROM corrected "
        "WHERE corrected.since < bucket.bucket_start + CASE bucket.grain "
        "WHEN 'hourly' THEN interval '1 hour' ELSE interval '24 hours' END "
        "AND corrected.until > bucket.bucket_start)"
    )


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can add a thread between the check and the change.
    op.execute(
        "LOCK TABLE analysis_thread, analysis_settings, analysis_spend, weather_site "
        "IN ACCESS EXCLUSIVE MODE"
    )
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM analysis_run WHERE state <> 'draft')")):
        raise RuntimeError(
            "analysis threads prevent this downgrade, because it would lose them; "
            "delete them or restore a backup"
        )
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM analysis_spend)")):
        raise RuntimeError(
            "spending records prevent this downgrade, because the budgets would start again; "
            "restore a backup from before the upgrade"
        )
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM weather_site)")):
        raise RuntimeError(
            "weather sites prevent this downgrade, because it would lose their history; "
            "delete them or restore a backup"
        )
    op.drop_table("weather_attempt")
    op.drop_table("weather_batch")
    op.drop_table("weather_site")
    op.drop_table("weather_settings")
    op.drop_table("analysis_spend")
    op.drop_table("analysis_turn")
    op.drop_table("analysis_run")
    op.drop_table("analysis_thread")
    op.drop_table("analysis_settings")
    op.drop_table("source_settings_history")
    op.drop_table("node_name")
