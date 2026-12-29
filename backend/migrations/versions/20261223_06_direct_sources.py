"""Share configuration and admission fences across MQTT and direct radios."""

from alembic import op

revision = "20261223_06"
down_revision = "20261223_05"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE mqtt_source_config RENAME TO source_configuration")
    op.execute(
        "ALTER TABLE source_configuration ADD COLUMN kind varchar(20) NOT NULL DEFAULT 'mqtt'"
    )
    op.execute(
        "ALTER TABLE source_coverage ADD COLUMN kind varchar(20) NOT NULL DEFAULT 'timeline'"
    )
    op.execute("""UPDATE source_coverage SET kind = CASE
        WHEN dropped_count > 0 OR note LIKE 'Observation loss: %' THEN 'loss'
        WHEN note = 'Gateway attribution uncertain since the last verified radio probe.'
            THEN 'uncertainty'
        ELSE 'timeline' END""")


def downgrade() -> None:
    raise RuntimeError(
        "Restore the pre-upgrade backup rather than discarding source configurations"
    )
