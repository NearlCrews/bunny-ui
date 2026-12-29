"""Add names on the tailnet, their reported state, and the sealed key that adds a device."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261225_19"
down_revision = "20261225_18"
branch_labels = None
depends_on = None


def _time(name: str, *, required: bool = True) -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=not required)


def upgrade() -> None:
    op.create_table(
        "publication",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column(
            "virtual_node_id", sa.String(80), sa.ForeignKey("virtual_node.id"), nullable=False
        ),
        sa.Column("label", sa.String(63), nullable=False),
        sa.Column("wanted", sa.Boolean(), nullable=False),
        sa.Column("source_id", sa.String(120), nullable=False),
        sa.Column("radio_node_id", sa.String(20), nullable=False),
        sa.Column("target_node_id", sa.String(20)),
        sa.Column(
            "replaces_id", sa.String(36), sa.ForeignKey("publication.id", ondelete="SET NULL")
        ),
        _time("retiring_since", required=False),
        sa.Column("device_id", sa.String(80)),
        sa.Column("device_revision", sa.Integer()),
        sa.Column("key_revision", sa.Integer()),
        _time("last_app_at", required=False),
        _time("created_at"),
        _time("updated_at"),
        sa.UniqueConstraint("label", name="uq_publication_label"),
    )
    op.create_index("ix_publication_virtual_node_id", "publication", ["virtual_node_id"])
    op.create_index("ix_publication_replaces_id", "publication", ["replaces_id"])
    op.create_table(
        "publication_status",
        sa.Column(
            "id",
            sa.String(36),
            sa.ForeignKey("publication.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tailnet", JSONB()),
        _time("tailnet_at", required=False),
        sa.Column("port", JSONB()),
        _time("port_at", required=False),
    )
    op.create_table(
        "tailscale_access",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("secret_key_id", sa.String(64)),
        sa.Column("secret_ciphertext", sa.LargeBinary()),
        sa.Column("state", sa.String(20), nullable=False),
        _time("expires_at", required=False),
        _time("checked_at", required=False),
        sa.CheckConstraint("id = 1", name="ck_tailscale_access_single"),
        sa.CheckConstraint(
            "(secret_key_id IS NULL) = (secret_ciphertext IS NULL)",
            name="ck_tailscale_access_secret",
        ),
    )


def downgrade() -> None:
    bind = op.get_bind()
    # No writer can add a name between the check and the change.
    op.execute("LOCK TABLE publication, tailscale_access IN ACCESS EXCLUSIVE MODE")
    if bind.scalar(sa.text("SELECT EXISTS (SELECT 1 FROM publication)")):
        raise RuntimeError(
            "published names prevent this downgrade, because their devices would stay in "
            "Tailscale; delete them or restore a backup"
        )
    op.drop_table("tailscale_access")
    op.drop_table("publication_status")
    op.drop_table("publication")
