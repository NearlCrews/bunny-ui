"""Derive receptions and link samples from the stored copies of one logical packet.

These rules have one definition. The projector stores their results as facts, and a query
applies them again to the copies inside its range. Nothing here reads or writes a table.
"""

from dataclasses import dataclass
from datetime import datetime
from itertools import pairwise
from typing import Any

from bunnyui.domain.movements import RouteDirection, RoutePath
from bunnyui.domain.observations import Protocol
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import MQTT_HOP, LinkRecord, PacketRecord, ReceptionRecord
from bunnyui.storage.ingest_tables import ObservationHistoryRow, ingestion_identity
from bunnyui.storage.meshcore_ingestion import (
    meshcore_links,
    meshcore_reception,
    meshcore_subject_id,
)
from bunnyui.storage.position_projection import is_native_node

ROUTE_DIRECTIONS: tuple[RouteDirection, ...] = ("forward", "reverse")


@dataclass(frozen=True)
class LinkSample:
    """A link record, with the signal strength of the reception that it measures.

    A neighbor report or a traceroute describes other receptions, so it has no strength.
    """

    record: LinkRecord
    rssi_dbm: float | None = None


def is_reportable(row: ObservationHistoryRow) -> bool:
    """Accept counted traffic, and a connected radio's own reports, as link evidence."""
    return row.counts_as_traffic or (
        row.payload["ingest_class"] == "local_report" and not row.possible_replay
    )


def different_headers(first: dict[str, Any], second: dict[str, Any]) -> bool:
    return any(
        first[name] is not None and second[name] is not None and first[name] != second[name]
        for name in ("port", "native_destination")
    )


def subject_node_id(row: ObservationHistoryRow) -> str | None:
    """Name the node that a row's telemetry describes, if the row establishes one."""
    if row.protocol == Protocol.MESHCORE:
        return meshcore_subject_id(row)
    if row.native_sender is None or not is_native_node(row.native_sender):
        return None
    return mesh_node_id(row.network_id, row.native_sender)


def delivery_pairs(rows: list[ObservationHistoryRow]) -> tuple[tuple[str, str], ...]:
    return tuple(sorted({(row.source_id, row.payload.get("connection", "mqtt")) for row in rows}))


def reception(row: ObservationHistoryRow) -> ReceptionRecord:
    if row.protocol == Protocol.MESHCORE:
        return meshcore_reception(row)
    data = row.payload
    receiver = (
        mesh_node_id(row.network_id, data["gateway_id"])
        if is_native_node(data["gateway_id"])
        else None
    )
    snr = data["snr_db"]
    if snr == 0 and "snr_presence_implicit" in row.notes:
        snr = None
    return ReceptionRecord(
        row.receipt_id,
        row.logical_id,
        row.source_id,
        receiver,
        row.received_at,
        data.get("connection", "mqtt"),
        data["ingest_class"],
        data["decode_state"],
        data["authenticity"],
        data["via_mqtt"],
        None if data["ingest_class"] == "local_report" else data["rssi_dbm"],
        None if data["ingest_class"] == "local_report" else snr,
        _reception_evidence(row),
        row.counts_as_traffic,
    )


def link_samples(packet: PacketRecord, rows: list[ObservationHistoryRow]) -> list[LinkSample]:
    """Sample every link that one packet's copies support, once each.

    Rows must be reportable copies of the packet, in receive order. Leaving some of them
    out can change which delivery is first, which pairs carried a report, and which
    traceroute copy is best.
    """
    if packet.protocol == Protocol.MESHCORE:
        return [
            LinkSample(record, reception(first).rssi_dbm)
            for record, first in meshcore_links(packet, rows)
        ]
    samples = _gateway_samples(rows)
    neighbor = next((row for row in rows if row.payload.get("neighbors")), None)
    if neighbor is not None:
        carrying = [
            row for row in rows if row.payload.get("neighbors") == neighbor.payload["neighbors"]
        ]
        pairs = delivery_pairs(carrying)
        source_ids = tuple(sorted({source for source, _ in pairs}))
        samples.extend(map(LinkSample, _neighbor_links(neighbor, source_ids, pairs)))
    for direction, report in route_reports(rows).items():
        path = _route_nodes(report, direction)
        hops = len(path) - 1
        signals = _route_signals(report, direction, hops)
        mqtt = _route_mqtt(report, direction, hops)
        request_id = report.payload["traceroute"]["request_id"]
        carrying = [
            row
            for row in rows
            if row.payload.get("traceroute")
            and row.payload["traceroute"]["request_id"] == request_id
            and not different_headers(report.payload, row.payload)
            and _route_nodes(row, direction) == path
            and _route_signals(row, direction, hops) == signals
            and _route_mqtt(row, direction, hops) == mqtt
        ]
        pairs = delivery_pairs(carrying)
        source_ids = tuple(sorted({source for source, _ in pairs}))
        samples.extend(map(LinkSample, _route_links(report, direction, source_ids, pairs)))
    return samples


def _reception_evidence(row: ObservationHistoryRow) -> str:
    """Name an RF evidence type only for a counted reception of another radio.

    Other observations keep an open provenance label that no evidence filter accepts.
    """
    data = row.payload
    if row.possible_replay:
        return "possible_replay"
    if not row.counts_as_traffic:
        return data["ingest_class"]
    if is_native_node(data["native_sender"]) and data["native_sender"] == data["gateway_id"]:
        # The packet is real traffic, but its own transmitter did not receive it.
        return "gateway_uplink"
    if not _direct(data):
        return "relayed_reception"
    return (
        "gateway_reported_reception"
        if data.get("connection", "mqtt") == "mqtt"
        else "local_reception"
    )


def _direct(data: dict[str, Any]) -> bool:
    return (
        0 < data["hop_start"] <= 7
        and data["hop_limit"] == data["hop_start"]
        and not data["via_mqtt"]
    )


def _gateway_samples(rows: list[ObservationHistoryRow]) -> list[LinkSample]:
    """Sample each gateway's reception of one packet once, however often it arrived.

    Rows share a logical packet and are in receive order, so the earliest delivery
    supplies the sample. A radio's local measurement and its MQTT claim stay separate
    evidence types, because BunnyUI measured only the first.
    """
    copies: dict[tuple[int, str], list[ObservationHistoryRow]] = {}
    for row in rows:
        data, evidence = row.payload, _reception_evidence(row)
        if (
            evidence in {"local_reception", "gateway_reported_reception"}
            and is_native_node(data["native_sender"])
            and is_native_node(data["gateway_id"])
        ):
            copies.setdefault((data["gateway_id"], evidence), []).append(row)
    samples: list[LinkSample] = []
    for (gateway, evidence), deliveries in copies.items():
        first = deliveries[0]
        measured = reception(first)
        receiver = mesh_node_id(first.network_id, gateway)
        record = LinkRecord(
            ingestion_identity("gateway-link", first.logical_id, str(gateway), evidence),
            mesh_node_id(first.network_id, first.payload["native_sender"]),
            receiver,
            receiver,
            first.source_id,
            evidence,
            measured.snr_db,
            first.received_at,
            "Unverified MQTT gateway reception claim; not local RF measurement."
            if evidence == "gateway_reported_reception"
            else "Direct radio reception report; signal describes the receiver input.",
            first.payload.get("connection", "mqtt"),
            tuple(sorted({row.source_id for row in deliveries})),
            delivery_pairs(deliveries),
        )
        samples.append(LinkSample(record, measured.rssi_dbm))
    return samples


def _neighbor_links(
    row: ObservationHistoryRow,
    source_ids: tuple[str, ...],
    pairs: tuple[tuple[str, str], ...],
) -> list[LinkRecord]:
    report = row.payload["neighbors"]
    if not is_native_node(report["reporter"]) or report["reporter"] != row.native_sender:
        return []
    receiver = mesh_node_id(row.network_id, report["reporter"])
    links: list[LinkRecord] = []
    for index, neighbor in enumerate(report["neighbors"]):
        # Reporter downlink state is unknown; zero alone cannot prove an RF neighbor.
        if not is_native_node(neighbor["native_id"]) or neighbor["snr_db"] == 0:
            continue
        sender = mesh_node_id(row.network_id, neighbor["native_id"])
        heard_at = neighbor.get("heard_at")
        if sender != receiver:
            links.append(
                LinkRecord(
                    ingestion_identity("neighbor-link", row.logical_id, str(index)),
                    sender,
                    receiver,
                    receiver,
                    row.source_id,
                    "reported_neighbor",
                    neighbor["snr_db"],
                    datetime.fromisoformat(heard_at) if heard_at else row.received_at,
                    "The radio's own list of the radios that it heard directly."
                    if heard_at
                    else "Neighbor module claim through MQTT; reporter downlink state unknown."
                    if row.payload.get("connection", "mqtt") == "mqtt"
                    else "Direct radio neighbor report; signal belongs to each reported neighbor.",
                    row.payload.get("connection", "mqtt"),
                    source_ids,
                    pairs,
                    report.get("interval_seconds"),
                )
            )
    return links


def _route_complete(row: ObservationHistoryRow, direction: str) -> bool:
    data, route = row.payload, row.payload["traceroute"]
    return (
        direction == "forward"
        or len(route[direction + "_snr_db"]) == len(route[direction]) + 1
        or data["gateway_id"] == data["native_destination"]
    )


def route_reports(rows: list[ObservationHistoryRow]) -> dict[str, ObservationHistoryRow]:
    """Choose observed, compatible path copies independently for each direction."""
    candidates = sorted(
        (
            row
            for row in rows
            if is_reportable(row)
            and row.payload.get("traceroute")
            and row.payload["traceroute"]["request_id"]
        ),
        key=lambda row: (row.received_at, row.receipt_id),
    )
    if not candidates:
        return {}
    first = candidates[0].payload
    candidates = [
        row
        for row in candidates
        if not different_headers(first, row.payload)
        and row.payload["traceroute"]["request_id"] == first["traceroute"]["request_id"]
    ]
    selected: dict[str, ObservationHistoryRow] = {}
    for direction in ROUTE_DIRECTIONS:
        supplied = [
            row
            for row in candidates
            if row.payload["traceroute"][direction]
            or row.payload["traceroute"][direction + "_snr_db"]
        ]
        if not supplied:
            continue
        reference = supplied[0].payload["traceroute"][direction]
        compatible = [
            row
            for row in supplied
            if all(
                first == second or not is_native_node(first) or not is_native_node(second)
                for first, second in zip(
                    reference, row.payload["traceroute"][direction], strict=False
                )
            )
        ]
        # max preserves the earliest receive/receipt tie from supplied's stable order.
        selected[direction] = max(
            compatible,
            key=lambda row: (
                len(row.payload["traceroute"][direction]),
                _route_complete(row, direction),
                sum(
                    value is not None for value in row.payload["traceroute"][direction + "_snr_db"]
                ),
            ),
        )
    return selected


def _route_nodes(row: ObservationHistoryRow, direction: str) -> list[int]:
    """List one direction's nodes in the order of travel, or nothing without a report.

    A node that did not name itself keeps its place, as an ID that is not a native node.
    """
    data, route = row.payload, row.payload["traceroute"]
    if (
        not route["request_id"]
        or not is_native_node(data["native_sender"])
        or not is_native_node(data["native_destination"])
        or not (route[direction] or route[direction + "_snr_db"])
    ):
        return []
    # The reply travels from the traced node, so the forward path ends at its sender.
    start, stop = (
        (data["native_destination"], data["native_sender"])
        if direction == "forward"
        else (data["native_sender"], data["native_destination"])
    )
    return [start, *route[direction], *([stop] if _route_complete(row, direction) else [])]


def _route_signals(
    row: ObservationHistoryRow, direction: str, hops: int
) -> tuple[float | None, ...]:
    """List the signal of each hop, or nothing if the list does not fit."""
    signals = row.payload["traceroute"][direction + "_snr_db"]
    return tuple(signals) if len(signals) == hops else ()


def _route_mqtt(row: ObservationHistoryRow, direction: str, hops: int) -> tuple[bool, ...]:
    """Say which hops went over MQTT, or nothing if none did or the list does not fit."""
    hop_flags = row.payload["traceroute"].get(direction + "_mqtt") or ()
    return tuple(hop_flags) if len(hop_flags) == hops else ()


def route_paths(rows: list[ObservationHistoryRow]) -> tuple[RoutePath, ...]:
    """Name the nodes of each reported direction, from the copies that its links use."""
    paths: list[RoutePath] = []
    for direction in ROUTE_DIRECTIONS:
        report = route_reports(rows).get(direction)
        nodes = _route_nodes(report, direction) if report is not None else []
        if report is not None and len(nodes) > 1:
            paths.append(
                RoutePath(
                    direction,
                    tuple(
                        mesh_node_id(report.network_id, node) if is_native_node(node) else None
                        for node in nodes
                    ),
                    _route_complete(report, direction),
                    native_ids=tuple(
                        f"!{node:08x}" if is_native_node(node) else None for node in nodes
                    ),
                    snr_db=_route_signals(report, direction, len(nodes) - 1),
                    mqtt=_route_mqtt(report, direction, len(nodes) - 1),
                    observed_at=report.received_at,
                    source_id=report.source_id,
                )
            )
    return tuple(paths)


def _route_links(
    row: ObservationHistoryRow,
    direction: str,
    source_ids: tuple[str, ...],
    pairs: tuple[tuple[str, str], ...],
) -> list[LinkRecord]:
    """Read one direction's hops from the copy that was chosen for it."""
    data, path = row.payload, _route_nodes(row, direction)
    signals = _route_signals(row, direction, len(path) - 1)
    over_mqtt = _route_mqtt(row, direction, len(path) - 1)
    links: list[LinkRecord] = []
    for index, (sender, receiver) in enumerate(pairwise(path)):
        if not is_native_node(sender) or not is_native_node(receiver) or sender == receiver:
            continue
        by_mqtt = bool(over_mqtt and over_mqtt[index])
        links.append(
            LinkRecord(
                ingestion_identity("route-link", row.logical_id, direction, str(index)),
                mesh_node_id(row.network_id, sender),
                mesh_node_id(row.network_id, receiver),
                mesh_node_id(row.network_id, data["native_sender"]),
                row.source_id,
                MQTT_HOP if by_mqtt else "traceroute",
                signals[index] if signals and not by_mqtt else None,
                row.received_at,
                f"Traceroute {direction} path claim; this hop went over MQTT, not by radio."
                if by_mqtt
                else f"Traceroute {direction} path claim.",
                data.get("connection", "mqtt"),
                source_ids,
                pairs,
            )
        )
    return links
