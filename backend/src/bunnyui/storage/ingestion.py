"""Fenced metadata admission and projector-owned observation persistence."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from bunnyui.domain.identity import IdentityError, KeyTrust
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    metric_state_key,
)
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui.domain.observations import (
    IdempotencyConflict,
    Protocol,
    WorkReceipt,
    require_utc,
    utc_now,
)
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW, REPLAY_WINDOW, STORED_BASIS
from bunnyui.domain.positions import FALLBACK_CLASSES
from bunnyui.domain.retention import StoragePressure
from bunnyui.domain.sources import SourceError, mesh_node_id
from bunnyui.domain.workspace import (
    PacketRecord,
    ReplayBatch,
    WorkspaceQuery,
    WorkspaceQueryTooLarge,
)
from bunnyui.storage.cached_snapshots import (
    CachedSnapshot,
    forget_repeats,
    identify_snapshot,
    nearest_reference,
    reference_values,
)
from bunnyui.storage.database import Database
from bunnyui.storage.evidence import (
    delivery_pairs,
    different_headers,
    is_reportable,
    link_samples,
    reception,
    route_reports,
)
from bunnyui.storage.evidence_projection import sync_packet_evidence
from bunnyui.storage.identity_keys import project_key_claim
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    PacketKeyRow,
    ingestion_identity,
)
from bunnyui.storage.ingestion_maintenance import (
    RAW_COVERAGE_NOTE,
    RAW_OMITTED,
    STORAGE_LIMIT,
    admitted_content,
    compact_receipt,
    discard_message_inputs,
    late_receipt_reason,
    omit_raw,
    receipt_matches,
    record_omission,
    record_temporary_detail,
    release_payload,
    storage_decision,
)
from bunnyui.storage.meshcore_ingestion import (
    meshcore_placeholder_name,
    meshcore_subject_id,
    project_meshcore,
    require_meshcore_network,
)
from bunnyui.storage.message_ingestion import admit_text, record_message
from bunnyui.storage.metadata_baseline import restore_baseline
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.node_names import remember_names
from bunnyui.storage.partition_maintenance import (
    ensure_ingestion_partitions as ensure_ingestion_partitions,
)
from bunnyui.storage.partition_maintenance import partitionable
from bunnyui.storage.position_projection import (
    is_fallback_metadata,
    metadata_class,
    position_record,
    positions_as_of,
    sync_position,
)
from bunnyui.storage.position_projection import is_native_node as _native
from bunnyui.storage.query_budget import MAX_HISTORY_QUERY_RECORDS, require_history_budget
from bunnyui.storage.rule_signals import admit_message, record_input
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
)
from sqlalchemy import ColumnElement, DateTime, String, delete, func, literal, select, tuple_
from sqlalchemy.orm import Session

MAX_QUERY_RECORDS = 250_000
MAX_IDENTITY_RECORDS = 250_000
REBUILD_PAGE = 500
OPAQUE_STATES = {"encrypted_no_matching_key", "encrypted_to_other_node"}
DECODED_STATES = {"decoded_by_gateway", "decrypted_by_hoptrellis", "decoded_by_radio"}
MUTABLE_REPORTS = {"traceroute", "routing", "neighborinfo"}
IDENTITY_BUDGET = "identity_record_budget"
_EARLIEST = datetime.min.replace(tzinfo=UTC)

type ProjectionResult = dict[str, str | bool | int]


class PostgresIngestionRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def append(self, delivery: IngestionDelivery) -> WorkReceipt:
        observation = delivery.observation
        require_utc(observation.received_at)
        if not 1 <= len(delivery.receipt_id) <= 120:
            raise SourceError("invalid_receipt_id")
        payload = encode_observation(observation)
        receipt_id = ingestion_identity("receipt", delivery.source_id, delivery.receipt_id)
        with self._database.session() as session:
            source = session.scalar(
                select(SourceConfigurationRow)
                .where(SourceConfigurationRow.id == delivery.source_id)
                .with_for_update()
            )
            current = session.get(SourceGenerationRow, (delivery.source_id, delivery.generation))
            origin = session.get(
                SourceGenerationRow, (delivery.source_id, delivery.origin_generation)
            )
            if (
                source is None
                or not source.settings.get("enabled", False)
                or source.generation != delivery.generation
                or current is None
                or current.revision != source.revision
                or current.network_id != source.network_id
                or (
                    not delivery.delayed
                    and (
                        delivery.origin_generation != delivery.generation
                        or delivery.network_id != source.network_id
                    )
                )
            ):
                raise SourceError("ingestion_fenced", 409)
            state = session.get(RuntimeState, 1)
            if delivery.restore_epoch is not None and (
                state is None or delivery.restore_epoch != str(state.epoch)
            ):
                raise SourceError("ingestion_restore_epoch", 409)
            if origin is None:
                raise SourceError("ingestion_origin_unknown", 409)
            if origin.network_id != delivery.network_id or (
                delivery.origin_generation > delivery.generation
            ):
                raise SourceError("ingestion_fenced", 409)
            meshcore = observation.protocol == Protocol.MESHCORE
            if meshcore != (source.kind == Protocol.MESHCORE):
                raise SourceError("ingestion_protocol_mismatch", 409)
            if meshcore:
                require_meshcore_network(session, delivery.network_id)
            existing = session.get(IngestionReceiptRow, receipt_id)
            if existing is not None:
                if (
                    existing.network_id != delivery.network_id
                    or existing.origin_generation != delivery.origin_generation
                    or not receipt_matches(session, existing, payload)
                ):
                    raise IdempotencyConflict("receipt already belongs to another observation")
                return WorkReceipt(receipt_id, duplicate=True)
            pressure = storage_decision(session)
            if not pressure.retain_detail:
                # Even a receipt without a payload would keep using storage. The caller
                # still holds the observation, and can submit it again later.
                raise SourceError("storage_admission_paused", 503)
            ingest_class = observation.ingest_class
            if observation.is_map_report and ingest_class in {"live", "delayed"}:
                ingest_class = "map_report"
            if delivery.delayed and ingest_class == "live":
                ingest_class = "delayed"
            content = admitted_content(session, payload, pressure)
            session.add(
                IngestionReceiptRow(
                    id=receipt_id,
                    source_id=delivery.source_id,
                    receipt_id=delivery.receipt_id,
                    generation=delivery.generation,
                    origin_generation=delivery.origin_generation,
                    network_id=delivery.network_id,
                    received_at=observation.received_at,
                    ingest_class=ingest_class,
                    payload=content.payload,
                    payload_digest=content.payload_digest,
                    retention_state=content.retention_state,
                    projected_at=None,
                    drop_reason=None,
                )
            )
            session.add(
                CommittedWork(
                    id=UUID(receipt_id),
                    idempotency_key=f"mqtt.observation:{receipt_id}",
                    kind="mqtt.observation",
                    payload={"receipt_id": receipt_id},
                    created_at=utc_now(),
                    processed_at=None,
                )
            )
            admit_message(session, receipt_id, delivery, ingest_class)
            admit_text(session, receipt_id, delivery)
            return WorkReceipt(receipt_id)


def project_observation(session: Session, payload: dict[str, Any]) -> ProjectionResult:
    """Project one admitted receipt into a daily partition that already exists.

    A receipt that is too old, or that storage cannot hold, is finished as dropped. That
    decision reads no payload and needs no partition.

    Every other receipt enters history in full, even while storage limits duplicates and
    telemetry. A late record can still make a duplicate the first copy of another packet, so
    maintenance reduces that detail only after no admissible record can.
    """
    receipt = session.get(IngestionReceiptRow, payload["receipt_id"], with_for_update=True)
    if receipt is None:
        raise SourceError("observation_receipt_unavailable")
    if receipt.projected_at is not None:
        return {"receipt_id": receipt.id, "status": "duplicate"}
    if not partitionable(receipt.received_at.astimezone(UTC).date()):
        raise SourceError("unsupported_receive_time")
    late = late_receipt_reason(session, receipt.received_at)
    if late is not None:
        return _finish(session, receipt, _dropped(receipt, late))
    pressure = storage_decision(session)
    if receipt.retention_state == STORAGE_LIMIT or not pressure.retain_detail:
        compact_receipt(session, receipt, STORAGE_LIMIT)
        return _finish(session, receipt, _dropped(receipt, STORAGE_LIMIT))
    observation = decode_observation(receipt.admitted_payload)
    if not pressure.retain_raw:
        omit_raw(session, receipt)
    snapshot = identify_snapshot(
        receipt.source_id, receipt.network_id, receipt.ingest_class, receipt.admitted_payload
    )
    if snapshot is None:
        result = _project_receipt(session, receipt, observation, pressure)
    else:
        result = _project_snapshot(session, receipt, observation, snapshot, pressure)
    if result["status"] != "dropped" and receipt.retention_state == RAW_OMITTED:
        record_omission(session, receipt, RAW_OMITTED, RAW_COVERAGE_NOTE)
    if result["status"] == "projected" and not pressure.retain_duplicate_detail:
        # History holds the same observation. An unchanged cached record is not in history,
        # so its receipt keeps the only copy.
        release_payload(session, receipt)
    return _finish(session, receipt, result)


def _finish(
    session: Session, receipt: IngestionReceiptRow, result: ProjectionResult
) -> ProjectionResult:
    receipt.projected_at = utc_now()
    if result["status"] in {"dropped", "unchanged"}:
        discard_message_inputs(session, receipt.id)
    if result["status"] == "dropped":
        receipt.drop_reason = str(result["reason"])
    return result


def _dropped(receipt: IngestionReceiptRow, reason: str) -> ProjectionResult:
    return {"receipt_id": receipt.id, "status": "dropped", "reason": reason}


def _limit_detail(
    session: Session,
    receipt: IngestionReceiptRow,
    row: ObservationHistoryRow,
    copies: Iterable[ObservationHistoryRow],
    pressure: StoragePressure,
) -> None:
    """Record which detail of a new counted copy is temporary under the storage decision.

    The copies include every copy of the packet that the new one joined.
    """
    if row.counts_as_traffic:
        record_temporary_detail(
            session,
            receipt,
            duplicate=not pressure.retain_duplicate_detail
            and any(
                item is not row and item.counts_as_traffic and item.logical_id == row.logical_id
                for item in copies
            ),
            telemetry=not pressure.retain_optional_telemetry and bool(row.payload["telemetry"]),
        )


def _project_snapshot(
    session: Session,
    receipt: IngestionReceiptRow,
    observation: MeshObservation,
    snapshot: CachedSnapshot,
    pressure: StoragePressure,
) -> ProjectionResult:
    """Store a cached record only when it changes what the source said just before it.

    Receive order decides what came before, whatever the arrival order. Every record
    keeps a reference, so each change of value stays in history as records fill in.
    """
    reference = CachedReceiptRow(
        **reference_values(snapshot, receipt.id, receipt.received_at), in_history=False
    )
    earlier = nearest_reference(session, reference, later=False)
    if earlier is not None and earlier.value_digest == reference.value_digest:
        # The admitted receipt stays complete. It describes nothing new, so history,
        # the node's metadata, and every age keep their first values.
        session.add(reference)
        return {"receipt_id": receipt.id, "status": "unchanged"}
    result = _project_receipt(session, receipt, observation, pressure)
    if result["status"] == "projected":
        reference.in_history = True
        session.add(reference)
        _restore_repeat(session, reference, pressure)
    return result


def _restore_repeat(session: Session, change: CachedReceiptRow, pressure: StoragePressure) -> None:
    """Add the first repeat after a late change to history, because it is now a change too.

    Later repeats of that value still describe nothing new. The receipt supplies its own
    identity, times, and metadata, and keeps the time when its work finished. A payload
    that no longer exists is never reconstructed, so the next one that does is used.
    """
    repeat = nearest_reference(session, change, later=True)
    if repeat is None or repeat.in_history:
        return
    receipt = session.get(IngestionReceiptRow, repeat.receipt_id)
    if receipt is not None and receipt.payload is not None:
        observation = decode_observation(receipt.payload)
        result = _project_receipt(session, receipt, observation, pressure)
        if result["status"] == "projected":
            repeat.in_history = True
            return
    forget_repeats(session, change)


def _project_receipt(
    session: Session,
    receipt: IngestionReceiptRow,
    observation: MeshObservation,
    pressure: StoragePressure,
) -> ProjectionResult:
    """Write one receipt to history. The caller records when the receipt's work finished."""
    if observation.protocol == Protocol.MESHCORE:
        return _project_meshcore(session, receipt, observation, pressure)
    data = {**receipt.admitted_payload, "ingest_class": receipt.ingest_class}
    row = ObservationHistoryRow(
        received_at=receipt.received_at,
        receipt_id=receipt.id,
        network_id=receipt.network_id,
        source_id=receipt.source_id,
        native_sender=observation.native_sender,
        packet_id=observation.packet_id,
        logical_id=ingestion_identity("packet", receipt.id),
        counts_as_traffic=False,
        possible_replay=False,
        notes=list(data["notes"]),
        payload=data,
    )
    # Until its key's other copies are known, a live or delayed copy counts.
    row.counts_as_traffic = _countable(row)
    keyed = _native(observation.native_sender) and observation.packet_id != 0
    existing = _neighborhood(session, row) if keyed else []
    if len(existing) >= MAX_IDENTITY_RECORDS:
        return _dropped(receipt, IDENTITY_BUDGET)
    session.add(row)
    prior_replays = {item.receipt_id for item in existing if item.possible_replay}
    change = _reclassify(session, row, existing)
    _project_nodes(session, row, observation)
    record_input(session, row, observation)
    record_message(session, row, observation)
    # A late record can turn a counted copy into a replay, or a replay into a counted
    # copy. Either change alters which stored claims support the node's metadata.
    reclassified = [
        item for item in existing if (item.receipt_id in prior_replays) != item.possible_replay
    ]
    for item in (row, *reclassified):
        sync_position(session, item)
    metadata_complete = True
    if (
        any(
            item.payload.get("node_claim")
            or item.payload.get("telemetry")
            or item.payload.get("position")
            for item in reclassified
        )
        and observation.native_sender is not None
    ):
        metadata_complete = _rebuild_metadata(
            session, receipt.network_id, observation.native_sender
        )
    # Any of these copies can have a new packet, count, or evidence label.
    sync_packet_evidence(
        session,
        {item.logical_id for item in change.copies},
        change.obsolete,
        rows=change.copies,
    )
    _limit_detail(session, receipt, row, change.copies, pressure)
    session.flush()
    return {
        "receipt_id": receipt.id,
        "packet_id": row.logical_id,
        "status": "projected",
        "possible_replay": row.possible_replay,
        "counts_as_traffic": row.counts_as_traffic,
        "metadata_complete": metadata_complete,
    }


def _project_meshcore(
    session: Session,
    receipt: IngestionReceiptRow,
    observation: MeshObservation,
    pressure: StoragePressure,
) -> ProjectionResult:
    """Apply the shared receipt and metadata rules around MeshCore's own identity rules."""
    change = project_meshcore(session, receipt, observation, MAX_IDENTITY_RECORDS)
    if change is None:
        return _dropped(receipt, IDENTITY_BUDGET)
    row = change.row
    _apply_meshcore_metadata(session, row)
    sync_position(session, row)
    sync_packet_evidence(
        session,
        {item.logical_id for item in change.copies},
        change.obsolete,
        rows=change.copies,
    )
    _limit_detail(session, receipt, row, change.copies, pressure)
    session.flush()
    return {
        "receipt_id": receipt.id,
        "packet_id": row.logical_id,
        "status": "projected",
        "possible_replay": False,
        "counts_as_traffic": row.counts_as_traffic,
        # A MeshCore copy never becomes a replay, so stored claims need no rebuild.
        "metadata_complete": True,
    }


def _lock_identities(session: Session, ids: Iterable[str | None]) -> dict[str, NodeIdentityRow]:
    """Lock the named identities in ID order, and read what is stored under each lock.

    A metadata change writes the whole note list. An operator can pin a key at any time, so
    notes that were read without the lock could bring back one that the pin removed.
    """
    # The refresh below replaces loaded values, so store pending changes first.
    session.flush()
    rows = session.scalars(
        select(NodeIdentityRow)
        .where(NodeIdentityRow.id.in_({id for id in ids if id is not None}))
        .order_by(NodeIdentityRow.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    return {row.id: row for row in rows}


def _apply_meshcore_metadata(session: Session, row: ObservationHistoryRow) -> None:
    subject = meshcore_subject_id(row)
    if subject is None:
        return
    identity = _lock_identities(session, (subject,)).get(subject)
    node = session.get(NodeProjection, subject)
    if identity is not None and node is not None:
        claim = row.payload.get("key_claim")
        if claim and claim["public_key"] == identity.native_key:
            remember_names(session, subject, row.received_at, claim.get("name"))
        apply_metadata(identity, node, row)


@dataclass
class _Occurrence:
    """One logical packet's copies. Its anchor is its first counted copy, if it has one."""

    anchor: ObservationHistoryRow
    # Live and delayed copies, then every other kind. Each list is in receive order.
    rows: list[ObservationHistoryRow] = field(default_factory=list[ObservationHistoryRow])
    excluded: list[ObservationHistoryRow] = field(default_factory=list[ObservationHistoryRow])
    logical_id: str = ""

    @property
    def copies(self) -> list[ObservationHistoryRow]:
        return [*self.rows, *self.excluded]


@dataclass(frozen=True)
class _PacketChange:
    """Every copy of each packet that changed, and the packet IDs that no copy uses now."""

    copies: tuple[ObservationHistoryRow, ...]
    obsolete: frozenset[str]


def _order(row: ObservationHistoryRow) -> tuple[datetime, str]:
    return row.received_at, row.receipt_id


def _before(at: datetime, span: timedelta) -> datetime:
    """Subtract a window without leaving the calendar."""
    return at - span if at - _EARLIEST > span else _EARLIEST


def _neighborhood(session: Session, row: ObservationHistoryRow) -> list[ObservationHistoryRow]:
    """Load the same-key copies that this one can affect, and the ones that decide its place.

    An earlier copy's classification depends only on copies before it, so stored results
    remain valid and three replay windows back hold every occurrence that is still needed.
    Going forward, no rule reaches across more than one replay window, so the first longer
    silence ends the search. The caller must refuse a result that reaches the budget.
    """
    history = ObservationHistoryRow
    found: list[ObservationHistoryRow] = []

    def load(*period: ColumnElement[bool]) -> bool:
        page = session.scalars(
            select(history)
            .where(
                history.network_id == row.network_id,
                history.native_sender == row.native_sender,
                history.packet_id == row.packet_id,
                *period,
            )
            .order_by(history.received_at, history.receipt_id)
            .limit(MAX_IDENTITY_RECORDS - len(found))
        ).all()
        found.extend(page)
        return bool(page)

    until = row.received_at + REPLAY_WINDOW
    more = load(
        history.received_at >= _before(row.received_at, STORED_BASIS), history.received_at <= until
    )
    while more and len(found) < MAX_IDENTITY_RECORDS and found[-1].received_at > row.received_at:
        reached, until = until, found[-1].received_at + REPLAY_WINDOW
        more = load(history.received_at > reached, history.received_at <= until)
    return sorted(found, key=_order)


def _countable(row: ObservationHistoryRow) -> bool:
    return row.payload["ingest_class"] in {"live", "delayed"} and not row.payload["is_map_report"]


def _same_payload(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return (
        first["fingerprint_kind"] == second["fingerprint_kind"]
        and first["fingerprint"] == second["fingerprint"]
        and not different_headers(first, second)
    )


def _different_payload(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return different_headers(first, second) or (
        first["fingerprint_kind"] == second["fingerprint_kind"]
        and first["fingerprint"] != second["fingerprint"]
    )


def _fallback_identity(session: Session, receipt_id: str, used: set[str], loaded: set[str]) -> str:
    """Name an occurrence whose rows' IDs all belong to earlier occurrences.

    A late anchor can move a copy away from the packet that took the copy's own
    derived ID. Reusing that ID would merge two packets into one stored row. Repeated
    moves can leave it on a packet that was not loaded, so stored packets count too.
    """
    id, split = ingestion_identity("packet", receipt_id), 0
    while id in used or (id not in loaded and session.get(LogicalPacketRow, id) is not None):
        split += 1
        id = ingestion_identity("packet", receipt_id, "split", str(split))
    return id


def _reclassify(
    session: Session, row: ObservationHistoryRow, stored: list[ObservationHistoryRow]
) -> _PacketChange:
    """Place a new copy, and rebuild in receive order only what its arrival can move.

    Counted copies before it keep their stored results, because those never depend on
    later copies. Every other kind of copy also looks forward by up to one replay window
    for its packet, so the recent ones are placed again. A packet that nothing joined or
    left is not written, and its ID stays the same.
    """
    before = {item.receipt_id: _classification(item) for item in stored}
    persisted = {item.logical_id for item in stored}
    members: dict[str, set[str]] = {}
    for item in stored:
        members.setdefault(item.logical_id, set()).add(item.receipt_id)
    excluded_since = _before(row.received_at, PROPAGATION_WINDOW + REPLAY_WINDOW)
    settled: list[ObservationHistoryRow] = []
    moving = [row]
    for item in stored:
        moves = (
            _order(item) > _order(row) if _countable(item) else item.received_at >= excluded_since
        )
        (moving if moves else settled).append(item)
    moving.sort(key=_order)
    complete_since = _before(row.received_at, STORED_BASIS - REPLAY_WINDOW)
    occurrences, unanchored = _settled_occurrences(settled, complete_since)
    loaded = {item.logical_id for item in moving if item is not row} | {
        occurrence.anchor.logical_id for occurrence in (*occurrences, *unanchored)
    }
    for item in moving:
        item.notes = list(item.payload["notes"])
        item.possible_replay = False
        item.counts_as_traffic = _countable(item)
        if item.counts_as_traffic:
            _place_counted(occurrences, item)
    occurrences.extend(unanchored)
    for item in moving:
        if not _countable(item):
            _place_excluded(occurrences, item)
    used: set[str] = set()
    changed: list[ObservationHistoryRow] = []
    for occurrence in occurrences:
        copies = occurrence.copies
        candidates = sorted(
            {item.logical_id for item in copies if item.logical_id not in used},
            key=lambda id: (id not in persisted, id),
        )
        occurrence.logical_id = (
            candidates[0]
            if candidates
            else _fallback_identity(session, occurrence.anchor.receipt_id, used, loaded)
        )
        used.add(occurrence.logical_id)
        for item in copies:
            item.logical_id = occurrence.logical_id
        if {item.receipt_id for item in copies} != members.get(occurrence.logical_id) or any(
            before.get(item.receipt_id) != _classification(item) for item in copies
        ):
            _write_packet(session, occurrence)
            changed.extend(copies)
    session.flush()
    obsolete = loaded - used
    if obsolete:
        session.execute(delete(LogicalPacketRow).where(LogicalPacketRow.id.in_(obsolete)))
        session.execute(delete(PacketKeyRow).where(PacketKeyRow.id.in_(obsolete)))
    return _PacketChange(tuple(changed), frozenset(obsolete))


def _classification(row: ObservationHistoryRow) -> tuple[str, bool, bool, tuple[str, ...]]:
    return row.logical_id, row.counts_as_traffic, row.possible_replay, tuple(row.notes)


def _settled_occurrences(
    rows: list[ObservationHistoryRow], complete_since: datetime
) -> tuple[list[_Occurrence], list[_Occurrence]]:
    """Restore stored packets, with and without a counted anchor, each in anchor order.

    Rows are in receive order. The oldest loaded rows can belong to a packet that began
    before them. Such a packet is too old for any copy that still moves, so it is left out
    instead of being given a wrong anchor.
    """
    groups: dict[str, list[ObservationHistoryRow]] = {}
    for row in rows:
        groups.setdefault(row.logical_id, []).append(row)
    anchored: list[_Occurrence] = []
    unanchored: list[_Occurrence] = []
    for copies in groups.values():
        counted = next((row for row in copies if row.counts_as_traffic), None)
        occurrence = _Occurrence(
            counted or copies[0],
            [row for row in copies if _countable(row)],
            [row for row in copies if not _countable(row)],
        )
        if occurrence.anchor.received_at >= complete_since:
            (unanchored if counted is None else anchored).append(occurrence)
    for occurrences in (anchored, unanchored):
        occurrences.sort(key=lambda item: _order(item.anchor))
    return anchored, unanchored


def _place_counted(occurrences: list[_Occurrence], row: ObservationHistoryRow) -> None:
    """Join the open occurrence, mark a possible replay, or anchor a new occurrence."""
    if occurrences and row.received_at - occurrences[-1].anchor.received_at <= PROPAGATION_WINDOW:
        occurrence = occurrences[-1]
        mutable = (
            row.payload["packet_type"] in MUTABLE_REPORTS
            or occurrence.anchor.payload["packet_type"] in MUTABLE_REPORTS
        )
        conflicts = different_headers if mutable else _different_payload
        if any(
            conflicts(member.payload, row.payload)
            for member in occurrence.rows
            if member.counts_as_traffic
        ):
            row.notes = [*row.notes, "suspected_collision"]
        occurrence.rows.append(row)
        return
    recent = [
        item
        for item in reversed(occurrences)
        if row.received_at - item.anchor.received_at <= REPLAY_WINDOW
    ]
    replay = next((item for item in recent if _holds_payload(item, row)), None)
    if replay is not None:
        row.counts_as_traffic, row.possible_replay = False, True
        row.notes = [*row.notes, "possible_replay"]
        replay.rows.append(row)
        return
    if any(
        _different_payload(member.payload, row.payload)
        for item in recent
        for member in item.rows
        if member.counts_as_traffic
    ):
        row.notes = [*row.notes, "packet_id_reused"]
    occurrences.append(_Occurrence(row, [row]))


def _place_excluded(occurrences: list[_Occurrence], row: ObservationHistoryRow) -> None:
    """Attach a copy that is not traffic to the first packet it can belong to."""
    for occurrence in occurrences:
        distance = abs(row.received_at - occurrence.anchor.received_at)
        if distance <= PROPAGATION_WINDOW or (
            distance <= REPLAY_WINDOW and _holds_payload(occurrence, row)
        ):
            occurrence.excluded.append(row)
            return
    occurrences.append(_Occurrence(row, [], [row]))


def _holds_payload(occurrence: _Occurrence, row: ObservationHistoryRow) -> bool:
    return any(
        _same_payload(member.payload, row.payload)
        for member in occurrence.rows
        if member.counts_as_traffic
    )


def _write_packet(session: Session, occurrence: _Occurrence) -> None:
    counting = [row for row in occurrence.rows if row.counts_as_traffic]
    metadata = next(
        (row for row in counting if row.payload["port"] is not None),
        counting[0] if counting else occurrence.anchor,
    )
    data = metadata.payload
    sender = (
        mesh_node_id(metadata.network_id, data["native_sender"])
        if _native(data["native_sender"])
        else f"unresolved:{metadata.receipt_id}"
    )
    destination = (
        mesh_node_id(metadata.network_id, data["native_destination"])
        if _native(data["native_destination"])
        else None
    )
    report_rows = [row for row in occurrence.copies if is_reportable(row)]
    reports = {
        "neighbors": next(
            (row.receipt_id for row in report_rows if row.payload.get("neighbors")), None
        ),
        **{
            "traceroute_" + direction: row.receipt_id
            for direction, row in route_reports(report_rows).items()
        },
    }
    notes = sorted({note for row in occurrence.copies for note in row.notes})
    packet = {
        "id": occurrence.logical_id,
        "protocol": "meshtastic",
        "network_id": metadata.network_id,
        "sender": sender,
        "destination": destination,
        "packet_id": data["packet_id"] or None,
        "packet_type": data["packet_type"],
        "provenance": "Source reports, not authenticated radio identity. " + "; ".join(notes),
    }
    session.merge(
        LogicalPacketRow(
            id=occurrence.logical_id,
            network_id=metadata.network_id,
            payload={
                "packet": packet,
                "reports": reports,
                "source_ids": sorted({row.source_id for row in counting}),
            },
        )
    )
    if counting and _native(data["native_sender"]) and data["packet_id"]:
        anchor = occurrence.anchor
        fingerprints = sorted(
            {(row.payload["fingerprint_kind"], row.payload["fingerprint"]) for row in counting}
        )
        session.merge(
            PacketKeyRow(
                id=occurrence.logical_id,
                network_id=anchor.network_id,
                native_sender=data["native_sender"],
                packet_id=data["packet_id"],
                first_received_at=anchor.received_at,
                expires_at=anchor.received_at + PROPAGATION_WINDOW + REPLAY_WINDOW,
                fingerprints=[{"kind": kind, "digest": digest} for kind, digest in fingerprints],
            )
        )


def ensure_meshtastic_node(
    session: Session, network: str, native: int | None, source: str
) -> str | None:
    if not _native(native):
        return None
    assert native is not None
    id = mesh_node_id(network, native)
    if session.get(NodeProjection, id) is None:
        session.add(
            NodeProjection(
                id=id,
                name=f"!{native:08x}",
                protocol="meshtastic",
                network_id=network,
                source_id=source,
                watched=False,
            )
        )
    if session.get(NodeIdentityRow, id) is None:
        session.add(
            NodeIdentityRow(
                id=id,
                network_id=network,
                native_id=native,
                public_key=None,
                identity_state="unverified",
                notes=["identity_claim_unverified"],
                metadata_at=None,
                name_at=None,
                metrics=[],
            )
        )
    return id


def _project_nodes(
    session: Session, row: ObservationHistoryRow, observation: MeshObservation
) -> None:
    if session.get(SourceProjection, row.source_id) is None:
        config = session.get(SourceConfigurationRow, row.source_id)
        session.add(
            SourceProjection(
                id=row.source_id,
                name=config.settings.get("name", row.source_id) if config else row.source_id,
                protocol="meshtastic",
                state="unknown",
                capabilities=["observe"],
            )
        )
        session.flush()
    natives = {observation.native_sender, observation.native_destination, observation.gateway_id}
    if observation.node_claim:
        natives.add(observation.node_claim.native_id)
    if observation.neighbors:
        natives.add(observation.neighbors.reporter)
        natives.update(entry.native_id for entry in observation.neighbors.neighbors)
    if observation.traceroute:
        natives.update(observation.traceroute.forward + observation.traceroute.reverse)
    for native in sorted(value for value in natives if value is not None):
        ensure_meshtastic_node(session, row.network_id, native, row.source_id)
    session.flush()
    claim = observation.node_claim
    claimed_id = (
        mesh_node_id(row.network_id, claim.native_id)
        if claim and _native(claim.native_id)
        else None
    )
    if claim is not None and claimed_id is not None:
        remember_names(session, claimed_id, row.received_at, claim.name, claim.short_name)
    if row.possible_replay:
        return
    sender = observation.native_sender
    sender_id = (
        mesh_node_id(row.network_id, sender) if sender is not None and _native(sender) else None
    )
    # A claim can be about a node other than its sender, so lock both together.
    identities = _lock_identities(session, (claimed_id, sender_id))
    identity = identities.get(claimed_id) if claimed_id is not None else None
    if identity is not None and claim is not None and claim.public_key:
        config = session.get(SourceConfigurationRow, row.source_id)
        direct_handshake = (
            config is not None
            and config.kind == "direct"
            and config.network_id == row.network_id
            and config.settings.get("expected_node_id", "").lower() == f"!{claim.native_id:08x}"
            and observation.connection in {"serial", "bluetooth", "tcp"}
            and observation.ingest_class == "device_cache"
            and observation.gateway_id == claim.native_id
            and "direct_radio_handshake" in observation.notes
        )
        try:
            project_key_claim(
                session,
                identity,
                claim.public_key,
                KeyTrust.DIRECT_HANDSHAKE if direct_handshake else KeyTrust.UNVERIFIED_CLAIM,
                row.received_at,
            )
        except IdentityError:
            identity.notes = sorted(set(identity.notes) | {"invalid_public_key_claim"})
    if sender_id is not None:
        identity = identities.get(sender_id)
        node = session.get(NodeProjection, sender_id)
        if identity is not None and node is not None:
            apply_metadata(identity, node, row)


def _metadata_eligible(
    row: ObservationHistoryRow,
    *,
    unknown: bool,
    prior_at: datetime | None,
    prior_fallback: bool = False,
) -> bool:
    """Cached claims fill missing attributes; normal observations supersede them."""
    if row.possible_replay:
        return False
    if is_fallback_metadata(row):
        return unknown
    return unknown or prior_fallback or prior_at is None or row.received_at >= prior_at


def apply_metadata(
    identity: NodeIdentityRow, node: NodeProjection, row: ObservationHistoryRow
) -> None:
    """Use the same precedence in incremental projection, rebuilds, and the baseline."""
    if row.possible_replay:
        return
    data = row.payload
    fallback = is_fallback_metadata(row)
    metadata_at = (
        datetime.fromisoformat(data["reported_at"])
        if fallback and data.get("reported_time_state") == "plausible" and data.get("reported_at")
        else None
        if fallback
        else row.received_at
    )
    notes = set(identity.notes)
    if identity.native_key is not None:
        claim = data.get("key_claim")
        about_node = bool(claim) and claim["public_key"] == identity.native_key
        placeholder = meshcore_placeholder_name(identity.native_key)
    else:
        claim = data.get("node_claim")
        about_node = bool(claim) and claim["native_id"] == identity.native_id
        placeholder = f"!{identity.native_id:08x}"
    if (
        claim
        and about_node
        and claim.get("name")
        and _metadata_eligible(
            row,
            unknown=identity.name_at is None and node.name == placeholder,
            prior_at=identity.name_at,
            prior_fallback="name_from_fallback_metadata" in notes,
        )
    ):
        node.name = claim["name"]
        if fallback:
            notes.add("name_from_fallback_metadata")
        else:
            identity.name_at = row.received_at
            notes.discard("name_from_fallback_metadata")
    metrics = {entry["name"]: entry for entry in identity.metrics}
    for metric in data["telemetry"]:
        state = metric_state_key(metric["name"])
        # Earlier builds could store both power metrics, so a report must supersede each one.
        priors = [entry for entry in metrics.values() if metric_state_key(entry["name"]) == state]
        if all(
            _metadata_eligible(
                row,
                unknown=False,
                prior_at=datetime.fromisoformat(prior["received_at"])
                if prior.get("received_at")
                else None,
                prior_fallback=prior.get("ingest_class") in FALLBACK_CLASSES,
            )
            for prior in priors
        ):
            for prior in priors:
                del metrics[prior["name"]]
            metrics[metric["name"]] = {
                **metric,
                "received_at": metadata_at.isoformat() if metadata_at is not None else None,
                "source_id": row.source_id,
                "ingest_class": metadata_class(row),
                "age_unknown": metadata_at is None,
            }
    identity.metrics = [metrics[name] for name in sorted(metrics)]
    if "name_from_fallback_metadata" in notes or any(
        entry.get("ingest_class") in FALLBACK_CLASSES for entry in metrics.values()
    ):
        notes.add("fallback_metadata_unverified")
    else:
        notes.discard("fallback_metadata_unverified")
    identity.notes = sorted(notes)
    if (
        not fallback
        and (claim or data.get("position") or data["telemetry"])
        and (identity.metadata_at is None or row.received_at >= identity.metadata_at)
    ):
        identity.metadata_at = row.received_at


# The earlier name of this rule. Existing callers still import it.
_apply_metadata = apply_metadata


def _rebuild_metadata(session: Session, network: str, native: int) -> bool:
    """Remove receipt-age effects when a late anchor reclassifies an earlier copy.

    The rebuild continues from the baseline of expired history, so a name or metric that
    only an expired report established stays in effect.
    """
    id = mesh_node_id(network, native)
    identity = _lock_identities(session, (id,)).get(id)
    node = session.get(NodeProjection, id)
    if identity is None or node is None:
        return True
    baseline = restore_baseline(session, identity, node)
    sent = [
        ObservationHistoryRow.network_id == network,
        ObservationHistoryRow.native_sender == native,
    ]
    if baseline is not None:
        sent += [
            # The first condition lets the planner skip whole partitions.
            ObservationHistoryRow.received_at >= baseline.received_at,
            tuple_(ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id)
            > tuple_(
                literal(baseline.received_at, DateTime(timezone=True)),
                literal(baseline.receipt_id, String()),
            ),
        ]
    bounded = select(ObservationHistoryRow.receipt_id).where(*sent).limit(MAX_IDENTITY_RECORDS + 1)
    count = session.scalar(select(func.count()).select_from(bounded.subquery())) or 0
    if count > MAX_IDENTITY_RECORDS:
        identity.notes = sorted(set(identity.notes) | {"metadata_history_budget"})
        return False
    # Stream the records, because a busy node can have months of full payloads.
    records = session.scalars(
        select(ObservationHistoryRow)
        .where(*sent)
        .order_by(ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id)
        .execution_options(yield_per=REBUILD_PAGE)
    )
    for record in records:
        apply_metadata(identity, node, record)
    identity.notes = sorted(set(identity.notes) - {"metadata_history_budget"})
    return True


def read_ingestion(session: Session, query: WorkspaceQuery) -> ReplayBatch:
    """Read complete bounded evidence slices; the domain owns authoritative totals.

    Positions include each node's selection state from before the range, so that the
    domain can continue it. Their receive times exclude them from the range's history.
    """
    since, until = query.range.since, query.range.until
    require_history_budget(session, since, until, MAX_QUERY_RECORDS)
    in_range = (
        ObservationHistoryRow.received_at >= since,
        ObservationHistoryRow.received_at < until,
    )
    rows = list(
        session.scalars(
            select(ObservationHistoryRow)
            .where(*in_range)
            .limit(min(MAX_QUERY_RECORDS, MAX_HISTORY_QUERY_RECORDS) + 1)
        )
    )
    if len(rows) > min(MAX_QUERY_RECORDS, MAX_HISTORY_QUERY_RECORDS):
        raise WorkspaceQueryTooLarge("workspace query exceeds ingestion record budget")
    packet_rows = list(
        session.scalars(
            select(LogicalPacketRow)
            .where(
                LogicalPacketRow.id.in_(select(ObservationHistoryRow.logical_id).where(*in_range))
            )
            .limit(MAX_QUERY_RECORDS + 1)
        )
    )
    earlier = positions_as_of(session, since, MAX_QUERY_RECORDS)
    if any(len(items) > MAX_QUERY_RECORDS for items in (rows, packet_rows, earlier)):
        raise WorkspaceQueryTooLarge("workspace query exceeds ingestion record budget")
    packets = tuple(PacketRecord(**row.payload["packet"]) for row in packet_rows)
    receptions = tuple(reception(row) for row in rows)
    reported = (position_record(row) for row in rows)
    positions = (*earlier, *(record for record in reported if record is not None))
    by_packet: dict[str, list[ObservationHistoryRow]] = {}
    for row in sorted(rows, key=lambda row: (row.received_at, row.receipt_id)):
        if is_reportable(row):
            by_packet.setdefault(row.logical_id, []).append(row)
    links = tuple(
        sample.record
        for packet in packets
        for sample in link_samples(packet, by_packet.get(packet.id, []))
    )
    if len(links) > MAX_QUERY_RECORDS:
        raise WorkspaceQueryTooLarge("workspace query exceeds ingestion evidence budget")
    return ReplayBatch(packets, receptions, positions, links, (), delivery_pairs(rows))
