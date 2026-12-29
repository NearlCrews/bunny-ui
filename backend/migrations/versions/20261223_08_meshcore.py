"""Store MeshCore public-key identities beside unchanged Meshtastic integer identities."""

import sqlalchemy as sa
from alembic import op

revision = "20261223_08"
down_revision = "20261223_07"
branch_labels = None
depends_on = None

HISTORY_IDENTITY = "ck_observation_history_protocol_identity"
NODE_IDENTITY = "ck_node_identity_projection_protocol_identity"
CONTENT_INDEX = "ix_observation_meshcore_content"


def upgrade() -> None:
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Validating and indexing retained history can outlast the interactive limit.
    op.execute("SET LOCAL statement_timeout = 0")
    for table in ("observation_history", "node_identity_projection"):
        op.add_column(
            table,
            sa.Column("protocol", sa.String(20), nullable=False, server_default="meshtastic"),
        )
        op.add_column(table, sa.Column("native_key", sa.String(64)))
    op.alter_column("node_identity_projection", "native_id", nullable=True)
    op.create_check_constraint(
        HISTORY_IDENTITY,
        "observation_history",
        "(protocol = 'meshtastic' AND native_key IS NULL) OR "
        "(protocol = 'meshcore' AND native_sender IS NULL AND packet_id = 0)",
    )
    op.create_check_constraint(
        NODE_IDENTITY,
        "node_identity_projection",
        "(protocol = 'meshtastic' AND native_id IS NOT NULL AND native_key IS NULL) OR "
        "(protocol = 'meshcore' AND native_id IS NULL AND native_key IS NOT NULL)",
    )
    op.create_index(
        CONTENT_INDEX,
        "observation_history",
        [
            "network_id",
            sa.text("(payload ->> 'fingerprint_kind')"),
            sa.text("(payload ->> 'fingerprint')"),
            "received_at",
        ],
        postgresql_where=sa.text("protocol = 'meshcore'"),
    )
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def downgrade() -> None:
    present = op.get_bind().execute(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM network_config WHERE protocol = 'meshcore') "
            "OR EXISTS (SELECT 1 FROM node_identity_projection WHERE protocol = 'meshcore') "
            "OR EXISTS (SELECT 1 FROM observation_history WHERE protocol = 'meshcore')"
        )
    )
    if present.scalar_one():
        raise RuntimeError("Restore the pre-upgrade backup rather than discarding MeshCore data")
    op.drop_index(CONTENT_INDEX, table_name="observation_history")
    op.drop_constraint(NODE_IDENTITY, "node_identity_projection", type_="check")
    op.drop_constraint(HISTORY_IDENTITY, "observation_history", type_="check")
    op.alter_column("node_identity_projection", "native_id", nullable=False)
    for table in ("node_identity_projection", "observation_history"):
        op.drop_column(table, "native_key")
        op.drop_column(table, "protocol")
