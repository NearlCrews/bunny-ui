"""Let an audit entry name any public identifier in full, including a MeshCore node ID."""

import sqlalchemy as sa
from alembic import op

revision = "20261224_15"
down_revision = "20261224_14"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "auth_audit",
        "target_id",
        existing_type=sa.String(80),
        type_=sa.String(120),
        existing_nullable=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can add a longer target between the check and the change.
    op.execute("LOCK TABLE auth_audit IN ACCESS EXCLUSIVE MODE")
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Reading retained entries can outlast the limit meant for interactive statements.
    op.execute("SET LOCAL statement_timeout = 0")
    if bind.scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM auth_audit WHERE char_length(target_id) > 80)")
    ):
        # A shortened target would name another node, or none.
        raise RuntimeError("long audit targets prevent this downgrade; restore a backup instead")
    op.alter_column(
        "auth_audit",
        "target_id",
        existing_type=sa.String(120),
        type_=sa.String(80),
        existing_nullable=False,
    )
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})
