"""Expose the selected traceroute receipt IDs without exposing packet payloads."""

from alembic import op

revision = "20261230_27"
down_revision = "20261229_26"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        CREATE VIEW traceroute_receipt AS
        SELECT
            id AS packet,
            payload #>> '{reports,traceroute_forward}' AS forward_receipt,
            payload #>> '{reports,traceroute_reverse}' AS reverse_receipt
        FROM logical_packet
        WHERE payload -> 'reports' ?| ARRAY['traceroute_forward', 'traceroute_reverse']
    """)


def downgrade() -> None:
    op.execute("DROP VIEW traceroute_receipt")
