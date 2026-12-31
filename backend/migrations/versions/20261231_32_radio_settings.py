"""Give each managed radio setting its own grant, and make room for MeshCore targets."""

import sqlalchemy as sa
from alembic import op

revision = "20261231_32"
down_revision = "20261230_31"
branch_labels = None
depends_on = None

INDEX = "ix_owner_operation_target"
NAMES = "'owner_read','owner_rename'"
OTHERS = (
    "'owner_display_read','owner_display_change','owner_remote_read','owner_remote_change',"
    "'owner_preset_read','owner_preset_change','owner_restart_read','owner_restart_change'"
)


def _index(operations: str) -> None:
    op.drop_index(INDEX, table_name="radio_command")
    op.create_index(
        INDEX,
        "radio_command",
        ["target_id", sa.text("sequence DESC")],
        postgresql_where=sa.text(f"operation IN ({operations})"),
    )


def upgrade() -> None:
    # A MeshCore node ID holds a network and a complete key.
    op.alter_column("radio_command", "target_id", type_=sa.String(120))
    # A saved grant covers the name alone. It never extends to another setting.
    op.add_column(
        "owner_enrollment",
        sa.Column("setting", sa.String(20), nullable=False, server_default="name"),
    )
    op.alter_column("owner_enrollment", "setting", server_default=None)
    op.drop_constraint("owner_enrollment_pkey", "owner_enrollment", type_="primary")
    op.create_primary_key("owner_enrollment_pkey", "owner_enrollment", ["target_id", "setting"])
    _index(f"{NAMES},{OTHERS}")


def downgrade() -> None:
    op.execute("LOCK TABLE radio_command, owner_enrollment IN SHARE MODE")
    retained = (
        op.get_bind()
        .exec_driver_sql(
            "SELECT 1 FROM radio_command"
            f" WHERE operation IN ({OTHERS})"
            " OR starts_with(target_id, 'meshcore:')"
            " UNION ALL SELECT 1 FROM owner_enrollment"
            " WHERE setting <> 'name' OR starts_with(target_id, 'meshcore:') LIMIT 1"
        )
        .first()
    )
    if retained is not None:
        raise RuntimeError(
            "Cannot downgrade while the database retains records of newer radio settings."
        )
    # The earlier version reads each name under its own key.
    op.execute(
        "UPDATE radio_command SET"
        " request = (request - 'value') || jsonb_build_object('long_name', request->'value')"
        f" WHERE operation IN ({NAMES}) AND request ? 'value'"
    )
    op.execute(
        "UPDATE radio_command SET evidence = jsonb_build_array("
        "(evidence->0) - 'value' - 'blocked' || jsonb_build_object("
        "'long_name', evidence->0->'value', 'rename_blocked_reason', evidence->0->'blocked'))"
        f" WHERE operation IN ({NAMES}) AND evidence->0 ? 'value'"
    )
    _index(NAMES)
    op.drop_constraint("owner_enrollment_pkey", "owner_enrollment", type_="primary")
    op.create_primary_key("owner_enrollment_pkey", "owner_enrollment", ["target_id"])
    op.drop_column("owner_enrollment", "setting")
    op.alter_column("radio_command", "target_id", type_=sa.String(80))
