"""Turn new live traffic into rule input, inside the transaction that classifies it.

Retained, cached, delayed, imported, and replayed records stop here, so no later step has
to recognize them. A signal exists only while an enabled rule uses its kind of input.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.packet_windows import PROPAGATION_WINDOW
from bunnyui.domain.rule_events import (
    MAX_EVENT_AGE,
    MAX_RECEPTIONS,
    MESSAGE_LIFETIME,
    input_refusal,
)
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.position_projection import is_native_node
from bunnyui.storage.rule_tables import (
    NeighborPairRow,
    NodeHeardRow,
    RuleMessageInputRow,
    RuleRow,
    RuleRuntimeRow,
    RuleSignalRow,
)
from bunnyui.storage.rule_world import own_radio_ids
from sqlalchemy import delete, func, literal_column, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

# A forged flood can fill this list, but not the database. The engine reports each loss.
MAX_PENDING_SIGNALS = 500
_INTEREST = "rule_interest"


@dataclass(frozen=True)
class _Interest:
    """What the enabled rules use, and which nodes are BunnyUI's own radios."""

    kinds: frozenset[tuple[str, str]]
    radios: frozenset[str]


def _interest(session: Session) -> _Interest:
    """Read the enabled rules once for each transaction."""
    found = session.info.get(_INTEREST)
    if found is None:
        rules = session.execute(
            select(RuleRow.network_id, RuleRow.trigger_kind).where(RuleRow.status == "enabled")
        )
        found = _Interest(
            frozenset((str(row.network_id), str(row.trigger_kind)) for row in rules),
            own_radio_ids(session),
        )
        session.info[_INTEREST] = found
    return cast(_Interest, found)


def admit_message(
    session: Session, receipt_id: str, delivery: IngestionDelivery, ingest_class: str
) -> None:
    """Keep the transient part of a channel message, if an enabled rule needs it."""
    message = delivery.observation.message
    # A rule answers only a channel message that one of its radios decoded.
    if (
        message is None
        or message.channel_index is None
        or message.direct
        or message.tapback
        or ingest_class != "live"
    ):
        return
    reads_text = session.scalars(
        select(RuleRow.reads_text).where(
            RuleRow.status == "enabled",
            RuleRow.network_id == delivery.network_id,
            RuleRow.trigger_kind == "message",
        )
    ).all()
    if reads_text:
        now = utc_now()
        useful = any(reads_text) and _engine_runs(session, now)
        session.add(
            RuleMessageInputRow(
                receipt_id=receipt_id,
                channel_index=message.channel_index,
                body=message.text if useful else None,
                created_at=now,
            )
        )


def _engine_runs(session: Session, now: datetime) -> bool:
    """Report whether the engine can still act on a message, and so may see its text."""
    ticked_at = session.scalar(select(RuleRuntimeRow.ticked_at).where(RuleRuntimeRow.id == 1))
    return ticked_at is not None and now - ticked_at <= MAX_EVENT_AGE


def expire_message_text(session: Session, now: datetime) -> None:
    """Delete text that nobody evaluated in time.

    Each source process calls this with its health report, so the limit also holds while the
    worker is stopped. It skips a row that the worker holds, because the worker deletes it.
    """
    expired = (
        select(RuleMessageInputRow.receipt_id)
        .where(RuleMessageInputRow.created_at < now - MESSAGE_LIFETIME)
        .with_for_update(skip_locked=True)
    )
    session.execute(delete(RuleMessageInputRow).where(RuleMessageInputRow.receipt_id.in_(expired)))


def record_input(
    session: Session, row: ObservationHistoryRow, observation: MeshObservation
) -> None:
    """Update what rules know about the sender, and record a signal for new live traffic."""
    message = (
        session.get(RuleMessageInputRow, row.receipt_id) if observation.port is not None else None
    )
    used = False
    sender = observation.native_sender
    if row.counts_as_traffic and sender is not None and is_native_node(sender):
        node_id = mesh_node_id(row.network_id, sender)
        first_heard = _heard(session, node_id, row)
        neighbors = _new_neighbors(session, row, observation)
        refusal = input_refusal(
            row.payload["ingest_class"],
            possible_replay=row.possible_replay,
            counts_as_traffic=row.counts_as_traffic,
        )
        if refusal is None:
            interest = _interest(session)
            if first_heard and (row.network_id, "node_first_heard") in interest.kinds:
                _add(session, row, "node_first_heard", f"node:{node_id}", node_id)
            if neighbors and (row.network_id, "neighbor_first_reported") in interest.kinds:
                _add(
                    session,
                    row,
                    "neighbor_first_reported",
                    f"neighbor:{row.receipt_id}",
                    neighbors[0],
                    details={"neighbor_id": neighbors[1], "new_neighbors": neighbors[2]},
                )
            if (
                message is not None
                and row.packet_id != 0
                and (row.network_id, "message") in interest.kinds
                and f"!{sender:08x}" not in interest.radios
            ):
                used = _hear_message(session, row, observation, message, node_id)
    if message is not None and not used:
        session.delete(message)


def _heard(session: Session, node_id: str, row: ObservationHistoryRow) -> bool:
    """Store the latest live reception, and report whether it is the first one ever."""
    statement = insert(NodeHeardRow).values(
        node_id=node_id, network_id=row.network_id, heard_at=row.received_at
    )
    latest = func.greatest(NodeHeardRow.heard_at, statement.excluded.heard_at)
    return bool(
        session.scalar(
            statement.on_conflict_do_update(
                index_elements=[NodeHeardRow.node_id], set_={"heard_at": latest}
            ).returning(literal_column("xmax = 0"))
        )
    )


def _new_neighbors(
    session: Session, row: ObservationHistoryRow, observation: MeshObservation
) -> tuple[str, str, int] | None:
    """Remember reported pairs. Return the reporter, one new neighbor, and their number."""
    report = observation.neighbors
    if report is None or not is_native_node(report.reporter):
        return None
    reporter = mesh_node_id(row.network_id, report.reporter)
    pairs = sorted(
        {
            mesh_node_id(row.network_id, entry.native_id)
            for entry in report.neighbors
            if is_native_node(entry.native_id)
        }
    )
    if not pairs:
        return None
    added = session.scalars(
        insert(NeighborPairRow)
        .values(
            [
                {"reporter_id": reporter, "neighbor_id": id, "first_at": row.received_at}
                for id in pairs
            ]
        )
        .on_conflict_do_nothing()
        .returning(NeighborPairRow.neighbor_id)
    ).all()
    return (reporter, min(added), len(added)) if added else None


def pending_signals(session: Session) -> int:
    waiting = select(func.count()).select_from(RuleSignalRow)
    return session.scalar(waiting.where(RuleSignalRow.processed_at.is_(None))) or 0


def _from_broker(row: ObservationHistoryRow) -> bool:
    return row.payload.get("connection", "mqtt") == "mqtt" or row.payload["via_mqtt"]


def _add(
    session: Session,
    row: ObservationHistoryRow,
    kind: str,
    key: str,
    node_id: str,
    *,
    receptions: list[dict[str, Any]] | None = None,
    details: dict[str, Any] | None = None,
) -> bool:
    if pending_signals(session) >= MAX_PENDING_SIGNALS:
        session.execute(
            update(RuleRuntimeRow).values(dropped_signals=RuleRuntimeRow.dropped_signals + 1)
        )
        return False
    return (
        session.scalar(
            insert(RuleSignalRow)
            .values(
                key=key,
                kind=kind,
                network_id=row.network_id,
                node_id=node_id,
                occurred_at=row.received_at,
                recorded_at=utc_now(),
                packet_id=row.packet_id or None,
                mqtt_only=_from_broker(row),
                receptions=receptions or [],
                details={**(details or {}), "_origin_receipt": row.receipt_id},
            )
            .on_conflict_do_nothing()
            .returning(RuleSignalRow.key)
        )
        is not None
    )


def _hear_message(
    session: Session,
    row: ObservationHistoryRow,
    observation: MeshObservation,
    message: RuleMessageInputRow,
    node_id: str,
) -> bool:
    """Add one reception to the logical message, and report whether the engine needs it.

    The key is the network, the sender, the packet ID that the sender chose, and the time. It
    does not use the logical packet ID, which can change when a late copy arrives.
    """
    key, signal = _occurrence(session, row)
    heard = {
        "receipt_id": row.receipt_id,
        "received_at": row.received_at.isoformat(),
        "source_id": row.source_id,
        "channel_index": message.channel_index,
        "via_mqtt": bool(row.payload["via_mqtt"]),
        "snr_db": _measured_snr(row),
        "rssi_dbm": row.payload["rssi_dbm"],
        "hops_away": observation.hop_start - observation.hop_limit
        if 0 < observation.hop_start >= observation.hop_limit
        else None,
    }
    if signal is None:
        return _add(session, row, "message", key, node_id, receptions=[heard])
    if (
        signal.processed_at is not None
        or len(signal.receptions) >= MAX_RECEPTIONS
        or any(item["source_id"] == row.source_id for item in signal.receptions)
    ):
        return False
    signal.receptions = [*signal.receptions, heard]
    signal.mqtt_only = signal.mqtt_only and _from_broker(row)
    return True


def _occurrence(session: Session, row: ObservationHistoryRow) -> tuple[str, RuleSignalRow | None]:
    """Find the message that this is a copy of, and the key for a new one.

    A radio can use a packet ID again. Copies of one message arrive within the propagation
    window, so two messages with the same ID never begin in the same period of that length.
    """
    base = f"message:{row.network_id}:{row.native_sender:08x}:{row.packet_id}"
    period = int(row.received_at.timestamp() // PROPAGATION_WINDOW.total_seconds())
    # Version 0.1.6 stored the key without a period.
    keys = [base, *(f"{base}:{number}" for number in (period - 1, period, period + 1))]
    found = session.scalars(select(RuleSignalRow).where(RuleSignalRow.key.in_(keys))).all()
    near = [item for item in found if abs(row.received_at - item.occurred_at) <= PROPAGATION_WINDOW]
    signal = min(near, key=lambda item: abs(row.received_at - item.occurred_at), default=None)
    return f"{base}:{period}", signal


def _measured_snr(row: ObservationHistoryRow) -> float | None:
    snr = row.payload["snr_db"]
    return None if snr == 0 and "snr_presence_implicit" in row.notes else snr


def reception_text(session: Session, receipt_id: str) -> str | None:
    """Return the text that one radio supplied, while it still exists."""
    row = session.get(RuleMessageInputRow, receipt_id)
    return row.body if row is not None else None


def live_input(session: Session, receipt: str, at: datetime | None) -> ObservationHistoryRow | None:
    """Read the current classification in case an earlier arrival moved the packet anchor."""
    if at is None:
        admitted = session.get(IngestionReceiptRow, receipt)
        if admitted is None:
            return None
        at = admitted.received_at
    row = session.get(ObservationHistoryRow, (at, receipt))
    if (
        row is None
        or input_refusal(
            row.payload["ingest_class"],
            possible_replay=row.possible_replay,
            counts_as_traffic=row.counts_as_traffic,
        )
        is not None
    ):
        return None
    return row


def reception_entries(value: object) -> list[object] | None:
    """Stored JSON is untrusted even when SQLAlchemy declares an array."""
    return cast(list[object], value) if isinstance(value, list) else None


def finish_signal(session: Session, signal: RuleSignalRow, now: datetime) -> None:
    """Keep the key, so that a late copy adds nothing, and delete the message text."""
    signal.processed_at = now
    for item in reception_entries(signal.receptions) or []:
        receipt = (
            cast(dict[str, object], item).get("receipt_id") if isinstance(item, dict) else None
        )
        if isinstance(receipt, str) and (row := session.get(RuleMessageInputRow, receipt)):
            session.delete(row)
