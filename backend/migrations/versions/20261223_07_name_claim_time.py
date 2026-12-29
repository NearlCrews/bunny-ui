"""Give each node name its own claim time, separate from telemetry and positions."""

import sqlalchemy as sa
from alembic import op

revision = "20261223_07"
down_revision = "20261223_06"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("node_identity_projection", sa.Column("name_at", sa.DateTime(timezone=True)))
    bind = op.get_bind()
    limit = bind.execute(sa.text("SELECT current_setting('statement_timeout')")).scalar_one()
    # Reading retained history can outlast the limit meant for interactive statements.
    op.execute("SET LOCAL statement_timeout = 0")
    # Without a retained claim, the shared time is a safe upper bound: no older
    # claim can replace the name. Fallback and unknown names stay open to any claim.
    op.execute("""UPDATE node_identity_projection AS identity
        SET name_at = identity.metadata_at
        FROM node_projection AS node
        WHERE node.id = identity.id
            AND node.name <> '!' || lpad(to_hex(identity.native_id), 8, '0')
            AND NOT identity.notes @> CAST('["name_from_fallback_metadata"]' AS jsonb)""")
    # Otherwise, take the name and its time from the latest normal claim. This is the
    # projector's rebuild rule, and it restores renames that newer telemetry blocked.
    op.execute("""WITH latest AS (
            SELECT DISTINCT ON (network_id, native_sender)
                network_id, native_sender, received_at,
                payload->'node_claim'->>'name' AS name
            FROM observation_history
            WHERE NOT possible_replay
                AND payload->>'ingest_class' NOT IN
                    ('retained', 'backlog', 'device_cache', 'cache', 'import', 'imported')
                AND payload->'node_claim'->'native_id' = to_jsonb(native_sender)
                AND payload->'node_claim'->>'name' <> ''
            ORDER BY network_id, native_sender, received_at DESC, receipt_id DESC
        ), dated AS (
            UPDATE node_identity_projection AS identity
            SET name_at = latest.received_at
            FROM latest
            WHERE identity.network_id = latest.network_id
                AND identity.native_id = latest.native_sender
            RETURNING identity.id, latest.name
        )
        UPDATE node_projection AS node
        SET name = dated.name
        FROM dated
        WHERE node.id = dated.id AND node.name <> dated.name""")
    bind.execute(sa.text("SELECT set_config('statement_timeout', :limit, true)"), {"limit": limit})
    # An observation that arrived before its source change stored a permission name here.
    op.execute("""UPDATE source_projection SET capabilities = CAST('["observe"]' AS jsonb)
        WHERE capabilities = CAST('["observe:read"]' AS jsonb)""")


def downgrade() -> None:
    op.drop_column("node_identity_projection", "name_at")
