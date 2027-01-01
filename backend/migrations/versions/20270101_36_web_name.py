"""Keep the name of the web page on the tailnet, and what is reported about it."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20270101_36"
down_revision = "20270101_35"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "web_name",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(63), nullable=False),
        sa.Column("sign_in_revision", sa.Integer()),
        sa.Column("sign_in_at", sa.DateTime(timezone=True)),
        sa.Column("sign_in_epoch", sa.String(36)),
        sa.Column("removing_since", sa.DateTime(timezone=True)),
        sa.CheckConstraint("id = 1", name="ck_web_name_singleton"),
    )
    op.create_table(
        "web_name_status",
        sa.Column(
            "id",
            sa.Integer(),
            sa.ForeignKey("web_name.id", ondelete="CASCADE"),
            primary_key=True,
            autoincrement=False,
        ),
        sa.Column("report", JSONB(), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("web_name_status")
    op.drop_table("web_name")
