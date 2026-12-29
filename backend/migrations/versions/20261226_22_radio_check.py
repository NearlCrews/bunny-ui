"""Add the checks of radios that have no source yet."""

import sqlalchemy as sa
from alembic import op

revision = "20261226_22"
down_revision = "20261226_21"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "radio_check",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor", sa.String(120), nullable=False),
        sa.Column("transport", sa.String(10), nullable=False),
        sa.Column("endpoint", sa.String(253), nullable=False),
        sa.Column("port", sa.Integer(), nullable=False),
        sa.Column("baudrate", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(20), nullable=False),
        sa.Column("code", sa.String(40)),
        sa.Column("node_id", sa.String(20)),
        sa.Column("name", sa.String(120)),
        sa.Column("firmware", sa.String(64)),
        sa.Column("source_id", sa.String(120)),
        sa.Column("claimed_by", sa.String(120)),
        sa.Column("secret_key_id", sa.String(64)),
        sa.Column("secret_ciphertext", sa.LargeBinary()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "(secret_key_id IS NULL) = (secret_ciphertext IS NULL)", name="ck_radio_check_secret"
        ),
    )


def downgrade() -> None:
    op.drop_table("radio_check")
