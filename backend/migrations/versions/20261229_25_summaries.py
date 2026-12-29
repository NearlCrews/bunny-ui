"""Save summary schedules and reserve their costs separately from questions."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261229_25"
down_revision = "20261227_24"
branch_labels = None
depends_on = None

TIME = sa.DateTime(timezone=True)


def _schema() -> str:
    bind = op.get_bind()
    name = bind.scalar(sa.text("SELECT pg_catalog.current_schema()"))
    return bind.dialect.identifier_preparer.quote_schema(name)


def _link_message_deletion() -> None:
    schema = _schema()
    # The worker and the connector can already delete stored message text in their existing
    # maintenance paths. The trigger removes its derivatives without granting them new reads.
    op.execute(f"""
        CREATE FUNCTION {schema}.remove_summary_copies() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $body$
        DECLARE
            affected varchar(36);
        BEGIN
            FOR affected IN
                SELECT run.id FROM {schema}.summary_run AS run
                WHERE EXISTS (
                    SELECT 1 FROM {schema}.summary_message AS covered
                    JOIN removed_summary_messages AS removed
                        ON removed.message_id = covered.message_id
                    WHERE covered.run_id = run.id
                )
                ORDER BY run.id FOR UPDATE OF run
            LOOP
                UPDATE {schema}.analysis_spend AS ledger
                SET cost = (
                    SELECT coalesce(sum(CASE WHEN request.state = 'sent' THEN request.worst_case
                        ELSE coalesce(request.cost, 0) END), 0)
                    FROM {schema}.summary_request AS request WHERE request.run_id = affected
                ), settled_at = statement_timestamp()
                WHERE ledger.run_id = affected AND ledger.purpose = 'summary'
                    AND ledger.settled_at IS NULL;

                DELETE FROM {schema}.summary_request WHERE run_id = affected;
                UPDATE {schema}.summary_run
                SET result = NULL, state = 'deleted', code = 'summary_messages_deleted',
                    finished_at = coalesce(finished_at, statement_timestamp())
                WHERE id = affected;
            END LOOP;
            RETURN NULL;
        END;
        $body$
    """)
    op.execute(f"REVOKE ALL ON FUNCTION {schema}.remove_summary_copies() FROM PUBLIC")
    op.execute(f"""
        CREATE TRIGGER remove_summary_copies
        AFTER DELETE ON {schema}.message_text
        REFERENCING OLD TABLE AS removed_summary_messages
        FOR EACH STATEMENT EXECUTE FUNCTION {schema}.remove_summary_copies()
    """)
    op.execute(f"""
        CREATE TRIGGER replace_summary_copies
        AFTER UPDATE ON {schema}.message_text
        REFERENCING OLD TABLE AS removed_summary_messages
        FOR EACH STATEMENT EXECUTE FUNCTION {schema}.remove_summary_copies()
    """)


def upgrade() -> None:
    op.add_column(
        "analysis_spend",
        sa.Column("purpose", sa.String(12), nullable=False, server_default="question"),
    )
    op.create_check_constraint(
        "ck_analysis_spend_purpose", "analysis_spend", "purpose IN ('question', 'summary')"
    )
    op.create_table(
        "summary_settings",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("month_limit", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("id = 1 AND month_limit >= 0", name="ck_summary_settings"),
    )
    op.execute("INSERT INTO summary_settings (id, month_limit) VALUES (1, 5000000)")
    op.create_table(
        "summary_sharing",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("target", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("started_at", TIME, nullable=False),
        sa.Column("ended_at", TIME),
        sa.CheckConstraint("kind IN ('channel', 'direct')", name="ck_summary_sharing_kind"),
        sa.CheckConstraint("ended_at >= started_at", name="ck_summary_sharing_window"),
        sa.UniqueConstraint("kind", "target", "revision", name="uq_summary_sharing_revision"),
    )
    op.create_index(
        "uq_summary_sharing_active",
        "summary_sharing",
        ["kind", "target"],
        unique=True,
        postgresql_where=sa.text("ended_at IS NULL"),
    )
    op.create_table(
        "summary_schedule",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("owner", sa.String(120), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("definition", JSONB(), nullable=False),
        sa.Column("next_at", TIME),
        sa.Column("reached_at", TIME),
        sa.Column("sequences", JSONB(), nullable=False),
        sa.Column("stopped_because", sa.String(60)),
        sa.Column("failures", sa.Integer(), nullable=False),
    )
    op.create_index("ix_summary_schedule_owner", "summary_schedule", ["owner"])
    op.create_index("ix_summary_schedule_next_at", "summary_schedule", ["next_at"])
    op.create_table(
        "summary_run",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "schedule_id",
            sa.String(36),
            sa.ForeignKey("summary_schedule.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("schedule_revision", sa.Integer(), nullable=False),
        sa.Column("scheduled_at", TIME, nullable=False),
        sa.Column("since", TIME, nullable=False),
        sa.Column("until", TIME, nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("code", sa.String(60)),
        sa.Column("model", sa.String(80), nullable=False),
        sa.Column("access_until", TIME),
        sa.Column("deadline_at", TIME, nullable=False),
        sa.Column("result", JSONB(none_as_null=True)),
        sa.Column("covered", sa.Integer(), nullable=False),
        sa.Column("not_stored", sa.Integer(), nullable=False),
        sa.Column("too_many", sa.Integer(), nullable=False),
        sa.Column("unsafe", sa.Integer(), nullable=False),
        sa.Column("sequences", JSONB(), nullable=False),
        sa.Column("created_at", TIME, nullable=False),
        sa.Column("finished_at", TIME),
        sa.Column("expires_at", TIME, nullable=False),
        sa.UniqueConstraint("schedule_id", "scheduled_at", name="uq_summary_run_occurrence"),
        sa.CheckConstraint("since < until", name="ck_summary_run_period"),
    )
    for column in ("schedule_id", "state", "created_at", "expires_at"):
        op.create_index(f"ix_summary_run_{column}", "summary_run", [column])
    op.create_table(
        "summary_request",
        sa.Column(
            "run_id",
            sa.String(36),
            sa.ForeignKey("summary_run.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("number", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("worst_case", sa.BigInteger(), nullable=False),
        sa.Column("cost", sa.BigInteger()),
        sa.Column("code", sa.String(60)),
        sa.Column("reply", JSONB(none_as_null=True)),
        sa.Column("sent_at", TIME),
    )
    op.create_table(
        "summary_message",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("request_number", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("position", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column(
            "message_id",
            sa.String(36),
            sa.ForeignKey("message_text.message_id", deferrable=True, initially="DEFERRED"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "request_number"],
            ["summary_request.run_id", "summary_request.number"],
            ondelete="CASCADE",
        ),
    )
    op.create_index("ix_summary_message_message_id", "summary_message", ["message_id"])
    _link_message_deletion()


def downgrade() -> None:
    op.execute(
        "LOCK TABLE analysis_spend, summary_settings, summary_schedule, summary_run, "
        "summary_request, summary_sharing IN ACCESS EXCLUSIVE MODE"
    )
    connection = op.get_bind()
    if connection.scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM summary_schedule) "
            "OR EXISTS (SELECT 1 FROM analysis_spend WHERE purpose = 'summary') "
            "OR EXISTS (SELECT 1 FROM summary_sharing) "
            "OR EXISTS (SELECT 1 FROM summary_settings WHERE month_limit <> 5000000)"
        )
    ):
        raise RuntimeError("saved summary settings, schedules, or spending prevent this downgrade")
    op.execute(f"DROP TRIGGER remove_summary_copies ON {_schema()}.message_text")
    op.execute(f"DROP TRIGGER replace_summary_copies ON {_schema()}.message_text")
    op.execute(f"DROP FUNCTION {_schema()}.remove_summary_copies()")
    for table in (
        "summary_message",
        "summary_request",
        "summary_run",
        "summary_schedule",
        "summary_sharing",
        "summary_settings",
    ):
        op.drop_table(table)
    op.drop_constraint("ck_analysis_spend_purpose", "analysis_spend", type_="check")
    op.drop_column("analysis_spend", "purpose")
