"""Compact, ordered references to the records that radios repeat from their saved nodes.

History stores such a record only when its value changes. A change can arrive after
repeats that the source received later, and the first of those repeats must then enter
history. These references locate it without copying a payload: each one names an admitted
receipt, and every lookup reads one neighbor in the primary key's order.
"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from bunnyui.domain.ingestion import metric_state_key
from bunnyui.domain.observations import Protocol
from bunnyui.storage.ingest_tables import (
    CachedReceiptRow,
    IngestionReceiptRow,
    ingestion_identity,
)
from bunnyui.storage.position_projection import is_native_node
from sqlalchemy import ColumnElement, DateTime, delete, literal, or_, select, tuple_
from sqlalchemy.dialects.postgresql import UUID as PGUUID
from sqlalchemy.orm import Session

# The Meshtastic adapter's note on a packet that the radio made from its node database.
SYNTHETIC_CACHE_NOTE = "firmware_synthetic_cache_packet"
_ORDER = tuple_(CachedReceiptRow.received_at, CachedReceiptRow.order_id)


@dataclass(frozen=True)
class CachedSnapshot:
    """What a radio's saved record describes, and a digest of what it says."""

    cache_key: str
    value_digest: str


def identify_snapshot(
    source_id: str, network_id: str, ingest_class: str, payload: dict[str, Any]
) -> CachedSnapshot | None:
    """Identify a record that a radio repeats from its saved nodes on every connection.

    A cached packet with its own ID is packet evidence, not a saved node record. A
    MeshCore contact includes the time of its last advert, so a new time is a change.
    Meshtastic's last-heard time moves with every reception, so its adapter ignores it,
    and so does this comparison. The receipt keeps both times.
    """
    if ingest_class != "device_cache":
        return None
    if payload["packet_id"] != 0 and SYNTHETIC_CACHE_NOTE not in payload.get("notes", ()):
        return None
    names = ["position", "telemetry"]
    if payload.get("protocol") == Protocol.MESHCORE:
        claim = payload.get("key_claim")
        subject = claim["public_key"] if claim else payload.get("sender_key")
        names += ["key_claim", "reported_at"]
    else:
        sender = payload.get("native_sender")
        subject = str(sender) if is_native_node(sender) else None
        names += ["node_claim", "neighbors", "traceroute"]
    value = {name: payload.get(name) for name in names}
    if subject is None or not any(value[name] for name in names if name != "reported_at"):
        return None
    metrics = sorted(metric_state_key(metric["name"]) for metric in value["telemetry"] or ())
    return CachedSnapshot(
        ingestion_identity(
            "cached-snapshot", source_id, network_id, subject, payload["packet_type"], *metrics
        ),
        hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest(),
    )


def reference_values(
    snapshot: CachedSnapshot, receipt_id: str, received_at: datetime
) -> dict[str, Any]:
    """Describe one receipt's place among the records that share its cache key.

    Records with equal receive times follow the order of their position IDs, because
    position selection breaks the same tie that way.
    """
    return {
        "cache_key": snapshot.cache_key,
        "received_at": received_at,
        "order_id": UUID(ingestion_identity("position", receipt_id)),
        "receipt_id": receipt_id,
        "value_digest": snapshot.value_digest,
    }


def _bound(reference: CachedReceiptRow) -> ColumnElement[Any]:
    return tuple_(
        literal(reference.received_at, DateTime(timezone=True)),
        literal(reference.order_id, PGUUID(as_uuid=True)),
    )


def nearest_reference(
    session: Session, reference: CachedReceiptRow, *, later: bool, stored_only: bool = False
) -> CachedReceiptRow | None:
    """Find the closest usable record before or after this one, under the same key.

    A repeat outside history is usable only while its receipt keeps its payload. Nothing
    else holds its observation, so a repeat without one no longer proves any value. A
    record that entered history stays usable after that history expires.
    """
    usable: ColumnElement[bool] = CachedReceiptRow.in_history.is_(True)
    if not stored_only:
        usable = or_(
            usable,
            select(IngestionReceiptRow.id)
            .where(
                IngestionReceiptRow.id == CachedReceiptRow.receipt_id,
                IngestionReceiptRow.payload.is_not(None),
            )
            .exists(),
        )
    statement = select(CachedReceiptRow).where(
        CachedReceiptRow.cache_key == reference.cache_key, usable
    )
    if later:
        statement = statement.where(_bound(reference) < _ORDER).order_by(
            CachedReceiptRow.received_at, CachedReceiptRow.order_id
        )
    else:
        statement = statement.where(_bound(reference) > _ORDER).order_by(
            CachedReceiptRow.received_at.desc(), CachedReceiptRow.order_id.desc()
        )
    return session.scalar(statement.limit(1))


def forget_repeats(session: Session, change: CachedReceiptRow) -> None:
    """Drop the references between a stored change and the next record in history.

    Those repeats could not enter history. If their references stayed, the next repeat
    would match them and stay out of history too, which would leave the change in effect.
    """
    following = nearest_reference(session, change, later=True, stored_only=True)
    statement = delete(CachedReceiptRow).where(
        CachedReceiptRow.cache_key == change.cache_key,
        CachedReceiptRow.in_history.is_(False),
        _bound(change) < _ORDER,
    )
    if following is not None:
        statement = statement.where(_bound(following) > _ORDER)
    session.execute(statement.execution_options(synchronize_session="fetch"))
