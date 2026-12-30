"""Find the retained reception paths for a bounded fleet page by sender."""

from alembic import op
from bunnyui.storage.fleet_evidence import bindings
from bunnyui.storage.models import SourceProjection
from bunnyui.storage.source_projection import remember_radio_identity
from sqlalchemy.orm import Session

revision = "20261230_29"
down_revision = "20261230_28"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index("ix_packet_fact_sender", "packet_fact", ["sender"])
    # Older collectors could verify a radio before it sent any traffic. Preserve that
    # known identity even if its source is disabled immediately after this upgrade.
    with Session(bind=op.get_bind()) as session:
        for binding in bindings(session):
            if session.get(SourceProjection, binding.source.source_id) is not None:
                remember_radio_identity(session, binding.target, binding.source.source_id)
        session.flush()


def downgrade() -> None:
    op.drop_index("ix_packet_fact_sender", table_name="packet_fact")
