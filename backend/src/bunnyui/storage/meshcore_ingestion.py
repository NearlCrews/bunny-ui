"""MeshCore identity, packet grouping, and evidence inside the shared ingestion pipeline.

MeshCore frames carry no packet ID, so a packet is one content digest heard within two
minutes of its first reception. Only full public keys identify nodes. Path references
stay unresolved, and a path never establishes who transmitted the copy that was heard.
A raw advert establishes and describes a node only when its adapter reports a verified
key that matches both its sender and its claim. Otherwise the claim stays in history
without creating, naming, positioning, or linking anything. Notes never decide this.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from bunnyui.domain.identity import KeyTrust
from bunnyui.domain.ingestion import MeshObservation
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import SourceError
from bunnyui.domain.workspace import (
    LinkRecord,
    PacketRecord,
    ReceptionRecord,
    SharedCopyReceptionRecord,
)
from bunnyui.storage.identity_keys import project_key_claim
from bunnyui.storage.ingest_tables import (
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
    ingestion_identity,
)
from bunnyui.storage.models import NodeProjection, SourceProjection
from bunnyui.storage.source_tables import NetworkRow, NodeIdentityRow, SourceConfigurationRow
from sqlalchemy import ColumnElement, Text, delete, literal_column, select
from sqlalchemy.orm import Session

PROPAGATION_WINDOW = timedelta(minutes=2)
TRAFFIC_CLASSES = {"live", "delayed"}
# Transport flood and flood. A direct route consumes its path, so an empty one says
# nothing about the last hop.
FLOOD_ROUTES = {0, 1}
NODE_ID_LIMIT = 120
UNSET_KEY = "0" * 64
# The authenticity class of a sender whose adapter verified its signature.
PUBLIC_KEY_VERIFIED = "public_key_verified"
# The packet type of a raw advert, as opposed to a contact or local report.
RAW_ADVERT = "advert"
TRACE = "trace"
# Notes that the MeshCore adapter attaches to raw adverts.
ADVERT_VERIFIED = "advert_signature_verified"
SHARED_ADVERT = "shared_advert_not_direct"
# The fallback metadata class of a claim that another node cached before sharing it.
SHARED_METADATA_CLASS = "cache"


@dataclass(frozen=True)
class MeshCoreChange:
    """A stored observation, every copy of each packet it changed, and replaced packet IDs."""

    row: ObservationHistoryRow
    copies: tuple[ObservationHistoryRow, ...]
    obsolete: frozenset[str] = frozenset()


def meshcore_node_id(network_id: str, public_key: str) -> str:
    id = f"meshcore:{network_id}:{public_key}"
    if len(id) > NODE_ID_LIMIT:
        raise SourceError("meshcore_network_id_limit")
    return id


def meshcore_placeholder_name(public_key: str) -> str:
    """Label an unnamed node with the six-byte prefix that MeshCore clients show."""
    return public_key[:12]


def require_meshcore_network(session: Session, network_id: str) -> None:
    """Refuse a receipt that the projector could not store under a MeshCore identity."""
    network = session.get(NetworkRow, network_id)
    if network is None or network.protocol != Protocol.MESHCORE:
        raise SourceError("ingestion_protocol_mismatch", 409)
    meshcore_node_id(network_id, UNSET_KEY)


def project_meshcore(
    session: Session, receipt: IngestionReceiptRow, observation: MeshObservation, budget: int
) -> MeshCoreChange | None:
    """Store one observation and its packet, or return None when its group is too large."""
    counted = receipt.ingest_class in TRAFFIC_CLASSES
    notes = list(observation.notes)
    if observation.path_refs:
        notes.append("path_references_unresolved")
    # The adapter can report the same note. The receipt payload keeps its original list.
    notes = list(dict.fromkeys(notes))
    row = ObservationHistoryRow(
        received_at=receipt.received_at,
        receipt_id=receipt.id,
        network_id=receipt.network_id,
        source_id=receipt.source_id,
        protocol=Protocol.MESHCORE.value,
        native_sender=None,
        native_key=_sender_key(observation),
        packet_id=0,
        logical_id=ingestion_identity("packet", receipt.id),
        counts_as_traffic=counted,
        possible_replay=False,
        notes=notes,
        payload={**receipt.admitted_payload, "ingest_class": receipt.ingest_class},
    )
    # Contacts and local status describe nodes. They never join a packet that was heard.
    neighbors = _neighborhood(session, row, budget) if counted else []
    if neighbors is None:
        return None
    _ensure_source(session, row.source_id)
    for key in (
        row.native_key,
        observation.destination_key,
        observation.gateway_key,
        _subject_key(row),
    ):
        ensure_meshcore_node(session, row.network_id, key, row.source_id)
    _promote_verified_sender(session, row)
    session.add(row)
    if counted:
        change = _regroup(session, row, neighbors)
    else:
        _write_packet(session, row.logical_id, [row])
        change = MeshCoreChange(row, (row,))
    session.flush()
    return change


def meshcore_subject_id(row: ObservationHistoryRow) -> str | None:
    """Name the node that a name, position, or telemetry value may describe."""
    return _node_id(row.network_id, _subject_key(row))


def meshcore_metadata_class(row: ObservationHistoryRow) -> str:
    """Classify what a row says about its subject, apart from the reception itself.

    A shared advert is live traffic, but its signed claims can be arbitrarily old.
    """
    return SHARED_METADATA_CLASS if _is_shared_advert(row) else row.payload["ingest_class"]


def meshcore_reception(row: ObservationHistoryRow) -> ReceptionRecord:
    data = row.payload
    record = SharedCopyReceptionRecord if _is_shared_advert(row) else ReceptionRecord
    return record(
        row.receipt_id,
        row.logical_id,
        row.source_id,
        _node_id(row.network_id, data["gateway_key"]),
        row.received_at,
        data["connection"],
        data["ingest_class"],
        data["decode_state"],
        data["authenticity"],
        data["via_mqtt"],
        data["rssi_dbm"],
        data["snr_db"],
        _reception_evidence(row),
        row.counts_as_traffic,
    )


def meshcore_links(
    packet: PacketRecord, rows: list[ObservationHistoryRow]
) -> list[tuple[LinkRecord, ObservationHistoryRow]]:
    """Sample each receiver's direct reception of one packet once, with the copy it measures.

    Rows share the packet and are in receive order. A reception supports an edge only
    when it names a sender itself and every copy of the packet agrees on that sender.
    """
    sender = packet.sender
    copies: dict[str, list[ObservationHistoryRow]] = {}
    for row in rows:
        receiver = _node_id(row.network_id, row.payload["gateway_key"])
        if (
            receiver is not None
            and _reception_evidence(row) == "local_reception"
            and _node_id(row.network_id, row.native_key) == sender
        ):
            copies.setdefault(receiver, []).append(row)
    links: list[tuple[LinkRecord, ObservationHistoryRow]] = []
    for receiver, deliveries in copies.items():
        first = deliveries[0]
        record = LinkRecord(
            ingestion_identity("gateway-link", packet.id, receiver, "local_reception"),
            sender,
            receiver,
            receiver,
            first.source_id,
            "local_reception",
            first.payload["snr_db"],
            first.received_at,
            "Zero-hop flood reception reported by the radio; sender identity is unverified."
            if _verified_key(first) is None
            else (
                "Zero-hop flood reception reported by the radio; the advertisement signature "
                "verifies the sender key, not the receiving radio or its measurements."
            ),
            first.payload["connection"],
            tuple(sorted({row.source_id for row in deliveries})),
            tuple(sorted({(row.source_id, row.payload["connection"]) for row in deliveries})),
        )
        links.append((record, first))
    return links


def _established(key: str | None) -> str | None:
    """Treat an all-zero key as absent. A sender can transmit one, but no node owns it."""
    return None if key == UNSET_KEY else key


def _node_id(network_id: str, key: str | None) -> str | None:
    key = _established(key)
    return meshcore_node_id(network_id, key) if key is not None else None


def _sender_key(observation: MeshObservation) -> str | None:
    """Return the sender that an observation establishes.

    Anyone can transmit an advert with any key, name, and position. Its sender counts
    only when the key was verified and the claim is about that same key.
    """
    key = _established(observation.sender_key)
    if observation.packet_type != RAW_ADVERT:
        return key
    claim = observation.key_claim
    if observation.authenticity != PUBLIC_KEY_VERIFIED or claim is None or claim.public_key != key:
        return None
    return key


def _subject_key(row: ObservationHistoryRow) -> str | None:
    if row.payload["packet_type"] == RAW_ADVERT:
        # An established advert sender already matches its claim.
        return row.native_key
    claim = row.payload["key_claim"]
    return _established(claim["public_key"]) if claim else row.native_key


def _verified_key(row: ObservationHistoryRow) -> str | None:
    """Return the sender key that a signature established. It never covers the gateway."""
    if row.payload["authenticity"] != PUBLIC_KEY_VERIFIED or _subject_key(row) != row.native_key:
        return None
    return row.native_key


def _is_shared_advert(row: ObservationHistoryRow) -> bool:
    """Report whether another node re-sent this advert from its cache."""
    return SHARED_ADVERT in row.notes


def _reception_evidence(row: ObservationHistoryRow) -> str:
    data = row.payload
    if not row.counts_as_traffic:
        return data["ingest_class"]
    if (
        data["route_type"] not in FLOOD_ROUTES
        or data["path_refs"]
        or data["via_mqtt"]
        # A trace path holds signal samples, so having no references proves nothing.
        or data["packet_type"] == TRACE
        # A shared advert restarts with an empty path.
        or _is_shared_advert(row)
    ):
        # As with unknown Meshtastic hops, this also covers a last hop nobody reported.
        return "relayed_reception"
    if row.native_key is not None and row.native_key == data["gateway_key"]:
        # A radio does not receive its own transmission.
        return "gateway_uplink"
    return "local_reception"


def known_hops(row: ObservationHistoryRow) -> int | None:
    """Count the repeaters in a path that the packet collected on its way, if it did."""
    data = row.payload
    if (
        data["route_type"] not in FLOOD_ROUTES
        or data["packet_type"] == TRACE
        or _is_shared_advert(row)
    ):
        return None
    return len(data["path_refs"]) or None


def _neighborhood(
    session: Session, row: ObservationHistoryRow, budget: int
) -> list[ObservationHistoryRow] | None:
    """Load the counted same-content receptions whose grouping this one can change.

    Two windows back always include the anchor of an occurrence that is still open.
    Going forward, a silent interval longer than one window starts a new occurrence
    wherever the earlier anchors are, so nothing after it can change.
    """
    history = ObservationHistoryRow
    text_value = history.payload.op("->>", return_type=Text())

    def page(size: int, *period: ColumnElement[bool]) -> list[ObservationHistoryRow]:
        # Literals, not parameters, let every plan match the partial expression index.
        statement = (
            select(history)
            .where(
                history.protocol == literal_column("'meshcore'"),
                history.network_id == row.network_id,
                text_value(literal_column("'fingerprint_kind'")) == row.payload["fingerprint_kind"],
                text_value(literal_column("'fingerprint'")) == row.payload["fingerprint"],
                history.counts_as_traffic.is_(True),
                *period,
            )
            .order_by(history.received_at, history.receipt_id)
            .limit(size)
        )
        return list(session.scalars(statement))

    found = page(
        budget,
        history.received_at >= row.received_at - 2 * PROPAGATION_WINDOW,
        history.received_at <= row.received_at + PROPAGATION_WINDOW,
    )
    while found and len(found) < budget and found[-1].received_at > row.received_at:
        edge = found[-1].received_at
        following = page(
            budget - len(found),
            history.received_at > edge,
            history.received_at <= edge + PROPAGATION_WINDOW,
        )
        if not following:
            break
        found.extend(following)
    return found if len(found) < budget else None


def _regroup(
    session: Session, row: ObservationHistoryRow, neighbors: list[ObservationHistoryRow]
) -> MeshCoreChange:
    """Anchor the new reception and every later one that its arrival can move."""
    position = (row.received_at, row.receipt_id)
    earlier = [item for item in neighbors if (item.received_at, item.receipt_id) < position]
    later = [item for item in neighbors if (item.received_at, item.receipt_id) > position]
    occurrences: list[list[ObservationHistoryRow]] = []
    if earlier:
        latest = earlier[-1].logical_id
        occurrences.append([item for item in earlier if item.logical_id == latest])
    for item in (row, *later):
        if (
            not occurrences
            or item.received_at - occurrences[-1][0].received_at > PROPAGATION_WINDOW
        ):
            occurrences.append([])
        occurrences[-1].append(item)
    replaced = {item.logical_id for item in later}
    used: set[str] = set()
    changed: list[ObservationHistoryRow] = []
    for members in occurrences:
        stored = [
            item.logical_id for item in members if item is not row and item.logical_id not in used
        ]
        if stored:
            logical_id = stored[0]
        elif row in members:
            logical_id = row.logical_id
        else:
            logical_id = _unused_packet_id(session, members[0].receipt_id, used)
        used.add(logical_id)
        if members[-1] in earlier:
            # The new reception did not join this occurrence, so it is unchanged.
            continue
        for item in members:
            item.logical_id = logical_id
        _write_packet(session, logical_id, members)
        changed.extend(members)
    session.flush()
    obsolete = replaced - used
    if obsolete:
        session.execute(delete(LogicalPacketRow).where(LogicalPacketRow.id.in_(obsolete)))
    return MeshCoreChange(row, tuple(changed), frozenset(obsolete))


def _unused_packet_id(session: Session, receipt_id: str, used: set[str]) -> str:
    """Name an occurrence whose stored IDs all stayed with earlier occurrences.

    Repeated late arrivals can leave this receipt's own ID on an occurrence outside
    the loaded neighborhood, so stored packets are checked as well.
    """
    id, split = ingestion_identity("packet", receipt_id), 0
    while id in used or session.get(LogicalPacketRow, id) is not None:
        split += 1
        id = ingestion_identity("packet", receipt_id, "split", str(split))
    return id


def _agreed(keys: Iterable[str | None]) -> tuple[str | None, bool]:
    """Return the single key that copies report, and whether they contradict each other."""
    distinct = {key for key in keys if _established(key) is not None}
    return (next(iter(distinct)) if len(distinct) == 1 else None), len(distinct) > 1


def _write_packet(session: Session, logical_id: str, members: list[ObservationHistoryRow]) -> None:
    first = members[0]
    counted = first.counts_as_traffic
    sender, sender_conflict = _agreed(
        item.native_key if counted else _subject_key(item) for item in members
    )
    targets = [item.payload["destination_key"] for item in members]
    destination, destination_conflict = _agreed(targets)
    notes = {note for item in members for note in item.notes}
    if sender_conflict:
        notes.add("sender_claims_conflict")
    if destination_conflict:
        notes.add("destination_claims_conflict")
    summary = "; ".join(sorted(notes))
    basis = "Source reports, not authenticated radio identity. "
    if sender is not None and any(_verified_key(item) == sender for item in members):
        basis = (
            "Advertisement signature verified for the sender key. "
            "Gateway, path, and signal values remain source reports. "
        )
    packet: dict[str, Any] = {
        "id": logical_id,
        "protocol": Protocol.MESHCORE.value,
        "network_id": first.network_id,
        "sender": _node_id(first.network_id, sender) or f"unresolved:{first.receipt_id}",
        "destination": _node_id(first.network_id, destination),
        "packet_id": None,
        "packet_type": first.payload["packet_type"],
        "provenance": basis + summary,
    }
    session.merge(
        LogicalPacketRow(
            id=logical_id,
            network_id=first.network_id,
            payload={
                "packet": packet,
                "reports": {},
                "source_ids": sorted({item.source_id for item in members}) if counted else [],
            },
        )
    )


def _ensure_source(session: Session, source_id: str) -> None:
    """Create a missing source entry with the capabilities of its configured mode.

    Invalid settings raise their own error. Only a source whose configuration no longer
    exists is stored under its ID, without any capabilities.
    """
    if session.get(SourceProjection, source_id) is not None:
        return
    config = session.get(SourceConfigurationRow, source_id)
    settings = MeshCoreSettings(**config.settings) if config is not None else None
    session.add(
        SourceProjection(
            id=source_id,
            name=settings.name if settings is not None else source_id,
            protocol=Protocol.MESHCORE.value,
            state="unknown",
            capabilities=list(settings.capabilities) if settings is not None else [],
        )
    )
    session.flush()


def ensure_meshcore_node(session: Session, network: str, key: str | None, source: str) -> None:
    key = _established(key)
    if key is None:
        return
    id = meshcore_node_id(network, key)
    if session.get(NodeProjection, id) is None:
        session.add(
            NodeProjection(
                id=id,
                name=meshcore_placeholder_name(key),
                protocol=Protocol.MESHCORE.value,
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
                protocol=Protocol.MESHCORE.value,
                native_id=None,
                native_key=key,
                public_key=None,
                identity_state="unverified",
                notes=["identity_claim_unverified"],
                metadata_at=None,
                name_at=None,
                metrics=[],
            )
        )
    session.flush()


def _promote_verified_sender(session: Session, row: ObservationHistoryRow) -> None:
    """Record a verified signature on its own subject, never on the reporting gateway.

    Nothing later lowers this state, and it never relabels an operator's pin. The key is
    the identity, so an unverified copy or a cached contact for the same key does not
    contradict an earlier valid signature.
    """
    key = _verified_key(row)
    if key is None:
        return
    # The row was first read without a lock, so an operator can have pinned the key since.
    identity = session.get(
        NodeIdentityRow,
        meshcore_node_id(row.network_id, key),
        with_for_update=True,
        populate_existing=True,
    )
    if identity is None:
        return
    project_key_claim(
        session, identity, bytes.fromhex(key), KeyTrust.SIGNATURE_VERIFIED, row.received_at
    )
    identity.notes = sorted({*identity.notes, ADVERT_VERIFIED})
