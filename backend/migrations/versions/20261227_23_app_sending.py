"""Add the choice whether apps that connect to a virtual node may send."""

import sqlalchemy as sa
from alembic import op

revision = "20261227_23"
down_revision = "20261226_22"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every endpoint could send until now.
    op.add_column(
        "virtual_node",
        sa.Column("can_send", sa.Boolean(), nullable=False, server_default=sa.true()),
    )
    op.alter_column("virtual_node", "can_send", server_default=None)


def downgrade() -> None:
    # No writer can turn sending off between the check and the change.
    op.execute("LOCK TABLE virtual_node IN ACCESS EXCLUSIVE MODE")
    if op.get_bind().scalar(
        sa.text("SELECT EXISTS (SELECT 1 FROM virtual_node WHERE NOT can_send)")
    ):
        raise RuntimeError(
            "a virtual node that must not send prevents this downgrade; "
            "let it send, delete it, or restore a backup"
        )
    op.drop_column("virtual_node", "can_send")
