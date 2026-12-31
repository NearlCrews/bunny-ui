"""Give each managed radio setting its own grant, and index the operations of a second one."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_32"
down_revision = "20261230_31"
branch_labels = None
depends_on = None

INDEX = "ix_owner_operation_target"


def _index(operations: str) -> None:
    op.drop_index(INDEX, table_name="radio_command")
    op.create_index(
        INDEX,
        "radio_command",
        ["target_id", sa.text("sequence DESC")],
        postgresql_where=sa.text(f"operation IN ({operations})"),
    )


def upgrade() -> None:
    # A saved grant covers the name alone. It never extends to another setting.
    op.add_column(
        "owner_enrollment",
        sa.Column("setting", sa.String(20), nullable=False, server_default="name"),
    )
    op.alter_column("owner_enrollment", "setting", server_default=None)
    op.drop_constraint("owner_enrollment_pkey", "owner_enrollment", type_="primary")
    op.create_primary_key("owner_enrollment_pkey", "owner_enrollment", ["target_id", "setting"])
    _index("'owner_read','owner_rename','owner_display_read','owner_display_change'")


def downgrade() -> None:
    op.execute("LOCK TABLE radio_command, owner_enrollment IN SHARE MODE")
    retained = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM radio_command"
            " WHERE operation IN ('owner_display_read','owner_display_change')"
            " UNION ALL SELECT 1 FROM owner_enrollment WHERE setting <> 'name' LIMIT 1"
        )
        .first()
    )
    if retained is not None:
        raise RuntimeError("Cannot downgrade while the database retains display timeout records.")
    _index("'owner_read','owner_rename'")
    op.drop_constraint("owner_enrollment_pkey", "owner_enrollment", type_="primary")
    op.create_primary_key("owner_enrollment_pkey", "owner_enrollment", ["target_id"])
    op.drop_column("owner_enrollment", "setting")
