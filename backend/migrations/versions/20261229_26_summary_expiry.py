"""Keep the same summary outcome when either retention pass expires message text."""

from alembic import op

revision = "20261229_26"
down_revision = "20261229_25"
branch_labels = None
depends_on = None


def upgrade() -> None:
    _replace_trigger(classify_expiry=True)


def _replace_trigger(*, classify_expiry: bool) -> None:
    bind = op.get_bind()
    name = bind.exec_driver_sql("SELECT pg_catalog.current_schema()").scalar_one()
    schema = bind.dialect.identifier_preparer.quote_schema(name)
    state = (
        "CASE WHEN expired THEN 'expired' ELSE 'deleted' END" if classify_expiry else "'deleted'"
    )
    code = (
        "CASE WHEN expired THEN 'summary_expired' ELSE 'summary_messages_deleted' END"
        if classify_expiry
        else "'summary_messages_deleted'"
    )
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {schema}.remove_summary_copies() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp
        AS $body$
        DECLARE
            affected varchar(36);
            expired boolean;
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
                SELECT bool_and(coalesce(message.text_state = 'expired', false))
                INTO expired
                FROM {schema}.summary_message AS covered
                JOIN removed_summary_messages AS removed
                    ON removed.message_id = covered.message_id
                LEFT JOIN {schema}.message AS message ON message.id = removed.message_id
                WHERE covered.run_id = affected;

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
                SET result = NULL,
                    state = {state},
                    code = {code},
                    finished_at = coalesce(finished_at, statement_timestamp())
                WHERE id = affected;
            END LOOP;
            RETURN NULL;
        END;
        $body$
    """)


def downgrade() -> None:
    _replace_trigger(classify_expiry=False)
