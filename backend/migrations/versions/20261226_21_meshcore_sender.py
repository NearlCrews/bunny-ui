"""Index the senders of MeshCore packets, so that a returning radio is found quickly."""

import sqlalchemy as sa
from alembic import op

revision = "20261226_21"
down_revision = "20261225_20"
branch_labels = None
depends_on = None

SENDER_INDEX = "ix_observation_meshcore_sender"


def upgrade() -> None:
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Indexing retained history can outlast the interactive limit.
    op.execute("SET LOCAL statement_timeout = 0")
    op.create_index(
        SENDER_INDEX,
        "observation_history",
        ["network_id", "native_key", "received_at"],
        postgresql_where=sa.text("native_key IS NOT NULL"),
    )
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})


def downgrade() -> None:
    op.drop_index(SENDER_INDEX, table_name="observation_history")
