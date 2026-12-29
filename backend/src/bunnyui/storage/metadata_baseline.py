"""Keep the names and metrics that expired history established.

A late record can make the projector rebuild a node's metadata from its stored history. That
history no longer reaches the first report after a day expires, so the rebuild would replace
a valid older name with a placeholder. The baseline holds the result of every expired row,
folded in receive order with the projector's own precedence rule, and a rebuild continues
from it.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from bunnyui.domain.observations import Protocol
from bunnyui.domain.rollups import BlockedReason, MaintenanceBlocked
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.meshcore_ingestion import meshcore_placeholder_name, meshcore_subject_id
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.position_projection import is_native_node
from bunnyui.storage.retention_tables import MaintenanceStateRow, NodeMetadataBaselineRow
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import DateTime, String, literal, select, tuple_
from sqlalchemy.orm import Session

MAX_FOLDED_ROWS = 1000
# The only identity notes that the metadata rule adds or removes.
METADATA_NOTES = frozenset({"name_from_fallback_metadata", "fallback_metadata_unverified"})

# Applies one row's name, metrics, and times to a node. The projector owns this rule, and
# the caller supplies it, so that the baseline can never follow a second version of it.
type MetadataRule = Callable[[NodeIdentityRow, NodeProjection, ObservationHistoryRow], None]


@dataclass(frozen=True)
class BaselinePosition:
    """The last history row, in receive order, that the baseline already includes."""

    received_at: datetime
    receipt_id: str


def fold_metadata(
    session: Session, until: datetime, rule: MetadataRule, *, limit: int = MAX_FOLDED_ROWS
) -> int:
    """Fold the next rows received before `until`, and return how many were read.

    A result below the limit means that the baseline now reaches `until`. Only settled rows
    can be folded, because a later reclassification could not be taken back.
    """
    if not 1 <= limit <= MAX_FOLDED_ROWS:
        raise ValueError("a metadata fold must read between 1 and 1000 rows")
    state = _state(session)
    if not state.late_fence_active:
        raise MaintenanceBlocked(BlockedReason.LATE_FENCE_INACTIVE)
    if state.settled_floor is None or until > state.settled_floor:
        raise MaintenanceBlocked(BlockedReason.NOT_SETTLED)
    if state.baseline_at is not None and state.baseline_at >= until:
        return 0
    statement = select(ObservationHistoryRow).where(ObservationHistoryRow.received_at < until)
    if state.baseline_at is not None:
        # The first condition lets the planner skip whole partitions.
        statement = statement.where(
            ObservationHistoryRow.received_at >= state.baseline_at,
            tuple_(ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id)
            > tuple_(
                literal(state.baseline_at, DateTime(timezone=True)),
                literal(state.baseline_receipt_id, String()),
            ),
        )
    rows = session.scalars(
        statement.order_by(
            ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id
        ).limit(limit)
    ).all()
    by_node: dict[str, list[ObservationHistoryRow]] = {}
    for row in rows:
        node_id = _subject(row)
        if node_id is not None:
            by_node.setdefault(node_id, []).append(row)
    for node_id, reports in sorted(by_node.items()):
        _fold_node(session, node_id, reports, rule)
    if len(rows) < limit:
        state.baseline_at, state.baseline_receipt_id = until, ""
    else:
        state.baseline_at, state.baseline_receipt_id = rows[-1].received_at, rows[-1].receipt_id
    session.flush()
    return len(rows)


def restore_baseline(
    session: Session, identity: NodeIdentityRow, node: NodeProjection
) -> BaselinePosition | None:
    """Reset a node's metadata to its baseline, and name the row after which to continue.

    Without a baseline, the node starts unnamed and every stored row still applies. The
    caller then applies its rule to later rows only, because the baseline has the others.
    """
    stored = session.get(NodeMetadataBaselineRow, identity.id, populate_existing=True)
    _load(identity, node, stored)
    at = session.execute(
        select(MaintenanceStateRow.baseline_at, MaintenanceStateRow.baseline_receipt_id)
    ).one_or_none()
    if at is None:
        return None
    received_at, receipt_id = at
    if received_at is None:
        return None
    return BaselinePosition(received_at.astimezone(UTC), receipt_id)


def _state(session: Session) -> MaintenanceStateRow:
    state = session.get(MaintenanceStateRow, 1, with_for_update=True, populate_existing=True)
    if state is None:
        raise RuntimeError("maintenance state is missing")
    return state


def _subject(row: ObservationHistoryRow) -> str | None:
    """Name the node that the projector describes with this row's claims."""
    if row.protocol == Protocol.MESHCORE:
        return meshcore_subject_id(row)
    if row.native_sender is None or not is_native_node(row.native_sender):
        return None
    return mesh_node_id(row.network_id, row.native_sender)


def _placeholder(identity: NodeIdentityRow) -> str:
    if identity.native_key is not None:
        return meshcore_placeholder_name(identity.native_key)
    return f"!{identity.native_id:08x}"


def _load(
    identity: NodeIdentityRow, node: NodeProjection, stored: NodeMetadataBaselineRow | None
) -> None:
    other_notes = set(identity.notes) - METADATA_NOTES
    if stored is None:
        node.name = _placeholder(identity)
        identity.name_at, identity.metadata_at, identity.metrics = None, None, []
        identity.notes = sorted(other_notes)
        return
    node.name = stored.name
    identity.name_at, identity.metadata_at = stored.name_at, stored.metadata_at
    identity.metrics = [dict(metric) for metric in stored.metrics]
    identity.notes = sorted(other_notes | set(stored.notes))


def _fold_node(
    session: Session, node_id: str, reports: list[ObservationHistoryRow], rule: MetadataRule
) -> None:
    current = session.get(NodeIdentityRow, node_id)
    if current is None:
        # The projector creates this row together with the first report. Skipping the
        # reports would lose their claims, so the partition must stay until it exists.
        raise MaintenanceBlocked(BlockedReason.EVIDENCE_INCOMPLETE)
    stored = session.get(NodeMetadataBaselineRow, node_id)
    # These copies never join the session, so the current projection does not change.
    identity = NodeIdentityRow(
        id=node_id,
        network_id=current.network_id,
        protocol=current.protocol,
        native_id=current.native_id,
        native_key=current.native_key,
        identity_state=current.identity_state,
        notes=[],
        metrics=[],
    )
    node = NodeProjection(id=node_id, name=_placeholder(identity))
    _load(identity, node, stored)
    for report in reports:
        rule(identity, node, report)
    if stored is None:
        stored = NodeMetadataBaselineRow(node_id=node_id)
        session.add(stored)
    stored.name, stored.name_at = node.name, identity.name_at
    stored.metadata_at, stored.metrics = identity.metadata_at, identity.metrics
    stored.notes = sorted(set(identity.notes) & METADATA_NOTES)
