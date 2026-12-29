"""Compact position checkpoints that answer "which position was in effect at this time".

Position precedence depends on every earlier report, because a coarse report can retain
a finer one. Each stored candidate therefore names the position in effect just after it.
A reader needs only the newest candidate before its window, and the position it names,
to continue the domain's selection with the reports inside the window.
"""

from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import batched
from typing import Any
from uuid import UUID

from bunnyui.domain.observations import Protocol
from bunnyui.domain.positions import (
    FALLBACK_CLASSES,
    WIRE_UNITS,
    select_position,
    valid_coordinates,
    valid_position,
)
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import PositionRecord
from bunnyui.storage.ingest_tables import (
    ObservationHistoryRow,
    PositionCandidateRow,
    ingestion_identity,
)
from bunnyui.storage.meshcore_ingestion import meshcore_metadata_class, meshcore_subject_id
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.sql_workspace import among
from sqlalchemy import (
    ColumnElement,
    DateTime,
    and_,
    delete,
    func,
    insert,
    literal,
    or_,
    select,
    true,
    tuple_,
    update,
)
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Session, aliased

CHECKPOINT_PAGE = 256
READ_PAGE = 5_000
ORIGINS = {"position_packet", "map_report", "device_cache", "local_report"}
EARLIEST_FIX = datetime(2020, 1, 1, tzinfo=UTC)


def is_native_node(value: int | None) -> bool:
    return value is not None and 0 < value < 0xFFFFFFFF


def metadata_class(row: ObservationHistoryRow) -> str:
    """Classify a row's names, metrics, and position, which can be older than its reception."""
    if row.protocol == Protocol.MESHCORE:
        return meshcore_metadata_class(row)
    return row.payload["ingest_class"]


def is_fallback_metadata(row: ObservationHistoryRow) -> bool:
    return metadata_class(row) in FALLBACK_CLASSES


def _position_node(row: ObservationHistoryRow) -> str | None:
    if row.protocol == Protocol.MESHCORE:
        return meshcore_subject_id(row)
    if row.native_sender is None or not is_native_node(row.native_sender):
        return None
    return mesh_node_id(row.network_id, row.native_sender)


def position_record(row: ObservationHistoryRow) -> PositionRecord | None:
    """Describe a stored report's position, including one that can never be selected."""
    report = row.payload.get("position")
    if not report or not valid_coordinates(report["longitude"], report["latitude"]):
        return None
    node = _position_node(row)
    if node is None:
        return None
    fix_time = datetime.fromisoformat(report["fix_time"]) if report.get("fix_time") else None
    fallback = is_fallback_metadata(row)
    plausible = fix_time is not None and EARLIEST_FIX <= fix_time <= row.received_at + timedelta(
        minutes=5
    )
    age = fix_time if fallback and plausible and fix_time is not None else row.received_at
    return PositionRecord(
        ingestion_identity("position", row.receipt_id),
        node,
        report["longitude"],
        report["latitude"],
        None,
        age,
        report["origin"] if report["origin"] in ORIGINS else "position_packet",
        report["precision_bits"],
        row.received_at,
        fix_time,
        "possible_replay" if row.possible_replay else metadata_class(row),
        fallback and not plausible,
    )


def is_selectable(record: PositionRecord) -> bool:
    return valid_position(record) and record.ingest_class != "possible_replay"


def advance(effective: PositionRecord | None, record: PositionRecord) -> PositionRecord:
    """Apply the domain's precedence to the next report of one node and one series."""
    if effective is None:
        return record
    received_at = record.received_at or record.observed_at
    selection = select_position((effective, record), until=received_at + timedelta(microseconds=1))
    return selection.effective or record


def candidate_values(record: PositionRecord, effective: PositionRecord) -> dict[str, Any]:
    return {
        "id": UUID(record.id),
        "effective_id": UUID(effective.id),
        "node_id": record.node,
        # The domain also treats a cached origin as a fallback, whatever its class.
        "fallback": record.ingest_class in FALLBACK_CLASSES or record.origin == "device_cache",
        "received_at": record.received_at,
        "observed_at": record.observed_at,
        "fix_time": record.fix_time,
        "longitude": record.longitude,
        "latitude": record.latitude,
        "precision_bits": record.precision_bits,
        "origin": record.origin,
        "ingest_class": record.ingest_class,
        "age_unknown": record.age_unknown,
    }


def candidate_record(row: PositionCandidateRow) -> PositionRecord:
    return PositionRecord(
        str(row.id),
        row.node_id,
        row.longitude,
        row.latitude,
        None,
        row.observed_at,
        row.origin,
        row.precision_bits,
        row.received_at,
        row.fix_time,
        row.ingest_class,
        row.age_unknown,
    )


@dataclass(frozen=True)
class _Place:
    """A location in one node's normal or fallback series."""

    node_id: str
    fallback: bool
    received_at: datetime
    id: UUID

    def series(self) -> tuple[ColumnElement[bool], ...]:
        return (
            PositionCandidateRow.node_id == self.node_id,
            PositionCandidateRow.fallback.is_(self.fallback),
        )

    def bound(self) -> ColumnElement[Any]:
        return tuple_(
            literal(self.received_at, DateTime(timezone=True)),
            literal(self.id, PGUUID(as_uuid=True)),
        )


_ORDER = tuple_(PositionCandidateRow.received_at, PositionCandidateRow.id)


def sync_position(session: Session, row: ObservationHistoryRow) -> None:
    """Store or withdraw one report's candidate after its row was added or reclassified."""
    if not row.payload.get("position"):
        return
    record = position_record(row)
    id = UUID(ingestion_identity("position", row.receipt_id))
    stored = session.get(PositionCandidateRow, id)
    if record is not None and is_selectable(record):
        if stored is None:
            _insert(session, record)
    elif stored is not None:
        place = _Place(stored.node_id, stored.fallback, stored.received_at, id)
        session.expunge(stored)
        session.execute(delete(PositionCandidateRow).where(PositionCandidateRow.id == id))
        _refold(session, place, _effective_before(session, place))


def _insert(session: Session, record: PositionRecord) -> None:
    values = candidate_values(record, record)
    place = _Place(values["node_id"], values["fallback"], values["received_at"], values["id"])
    effective = advance(_effective_before(session, place), record)
    session.execute(insert(PositionCandidateRow), [candidate_values(record, effective)])
    _refold(session, place, effective)


def _effective_before(session: Session, place: _Place) -> PositionRecord | None:
    newest = (
        select(PositionCandidateRow.effective_id)
        .where(*place.series(), place.bound() > _ORDER)
        .order_by(PositionCandidateRow.received_at.desc(), PositionCandidateRow.id.desc())
        .limit(1)
    )
    effective_id = session.scalar(newest)
    if effective_id is None:
        return None
    row = session.scalars(
        select(PositionCandidateRow)
        .where(PositionCandidateRow.id == effective_id)
        .execution_options(populate_existing=True)
    ).one()
    return candidate_record(row)


def _refold(session: Session, place: _Place, effective: PositionRecord | None) -> None:
    """Correct later checkpoints, in pages, until one already holds the right position.

    Selection depends only on the effective position and the reports after it. Once a
    stored checkpoint agrees, every later one agrees too.
    """
    while True:
        rows = list(
            session.scalars(
                select(PositionCandidateRow)
                .where(*place.series(), place.bound() < _ORDER)
                .order_by(PositionCandidateRow.received_at, PositionCandidateRow.id)
                .limit(CHECKPOINT_PAGE)
                .execution_options(populate_existing=True)
            )
        )
        changed: list[dict[str, UUID]] = []
        settled = len(rows) < CHECKPOINT_PAGE
        for row in rows:
            effective = advance(effective, candidate_record(row))
            if row.effective_id == UUID(effective.id):
                settled = True
                break
            changed.append({"id": row.id, "effective_id": UUID(effective.id)})
        if changed:
            session.execute(update(PositionCandidateRow), changed)
        if settled:
            return
        place = replace(place, received_at=rows[-1].received_at, id=rows[-1].id)


def positions_as_of(
    session: Session, cutoff: datetime, limit: int, node_ids: Collection[str] | None = None
) -> tuple[PositionRecord, ...]:
    """Read each node's newest candidates before a cutoff, with the positions they retain.

    These records only seed selection. Callers must not present them as reports that
    were received inside a later window. At most limit + 1 records are returned. Without
    node IDs, every known node is read.
    """
    ids: set[UUID] = set()
    for fallback in (False, True):
        newest = (
            select(PositionCandidateRow.id, PositionCandidateRow.effective_id)
            .where(
                PositionCandidateRow.node_id == NodeProjection.id,
                PositionCandidateRow.fallback.is_(fallback),
                PositionCandidateRow.received_at < cutoff,
            )
            .order_by(PositionCandidateRow.received_at.desc(), PositionCandidateRow.id.desc())
            .limit(1)
            .correlate(NodeProjection)
            .lateral("newest")
        )
        pairs = (
            select(newest.c.id, newest.c.effective_id)
            .select_from(NodeProjection)
            .join(newest, true())
            .limit(limit + 1)
        )
        if node_ids is not None:
            pairs = pairs.where(among(NodeProjection.id, node_ids))
        for id, effective_id in session.execute(pairs):
            ids.update((id, effective_id))
    records: list[PositionRecord] = []
    for page in batched(sorted(ids)[: limit + 1], READ_PAGE, strict=False):
        rows = session.scalars(
            select(PositionCandidateRow).where(PositionCandidateRow.id.in_(page))
        )
        records.extend(candidate_record(row) for row in rows)
    return tuple(records)


def recent_candidates(
    session: Session, since: datetime, until: datetime, limit: int, node_ids: Collection[str]
) -> tuple[PositionRecord, ...]:
    """Read each node's newest selectable reports in a half-open range.

    At most limit records are returned for each node and series. Possible replays are
    not candidates, so a complete history must add them.
    """
    records: list[PositionRecord] = []
    for fallback in (False, True):
        newest = (
            select(PositionCandidateRow)
            .where(
                PositionCandidateRow.node_id == NodeProjection.id,
                PositionCandidateRow.fallback.is_(fallback),
                PositionCandidateRow.received_at >= since,
                PositionCandidateRow.received_at < until,
            )
            .order_by(PositionCandidateRow.received_at.desc(), PositionCandidateRow.id.desc())
            .limit(limit)
            .correlate(NodeProjection)
            .lateral("recent")
        )
        rows = session.scalars(
            select(aliased(PositionCandidateRow, newest))
            .select_from(NodeProjection)
            .join(newest, true())
            .where(among(NodeProjection.id, node_ids))
        )
        records.extend(candidate_record(row) for row in rows)
    return tuple(records)


def valid_location(
    longitude: ColumnElement[Any],
    latitude: ColumnElement[Any],
    precision_bits: ColumnElement[Any],
    precision_m: ColumnElement[Any] | None = None,
) -> ColumnElement[bool]:
    """Apply the domain's position validity to stored values, where null means absent.

    A coordinate rounds to zero wire units at half a unit or less, so only a pair that
    the domain reads as unset is left out.
    """
    rules = [
        longitude.between(-180, 180),
        latitude.between(-90, 90),
        or_(func.abs(longitude * WIRE_UNITS) > 0.5, func.abs(latitude * WIRE_UNITS) > 0.5),
        or_(precision_bits.is_(None), precision_bits.between(0, 32)),
    ]
    if precision_m is not None:
        rules.append(or_(precision_m.is_(None), precision_m >= 0))
    return and_(*rules)
