"""Explicit test-only growth fixture; never selected by an HTTP path or file name."""

from datetime import timedelta

from bunnyui.domain.observations import FixtureBatch, Node, Protocol, Source
from bunnyui.domain.workspace import (
    REFERENCE_TIME,
    LinkRecord,
    PacketRecord,
    PositionRecord,
    ReceptionRecord,
    ReplayBatch,
)


def scale_batch(node_count: int = 5000, packet_count: int = 6000) -> FixtureBatch:
    if not 3 <= node_count <= 10_000 or not 1 <= packet_count <= 100_000:
        raise ValueError("scale fixture exceeds its explicit test budget")
    source = Source(
        "scale-radio", "Synthetic scale radio", Protocol.MESHTASTIC, "simulated", ("observe",)
    )
    nodes = tuple(
        Node(
            f"scale-node-{index:05d}",
            f"Synthetic Node {index:05d}",
            Protocol.MESHTASTIC,
            "scale-network",
            source.id,
        )
        for index in range(node_count)
    )
    packets = tuple(
        PacketRecord(
            f"scale-packet-{index:06d}",
            "meshtastic",
            "scale-network",
            nodes[index % node_count].id,
            None,
            index % 100,
            "telemetry",
            "authored synthetic scale identity",
        )
        for index in range(packet_count)
    )
    receptions = tuple(
        ReceptionRecord(
            f"scale-rx-{index:06d}-{copy}",
            packet.id,
            source.id,
            nodes[(index + 1) % node_count].id,
            REFERENCE_TIME - timedelta(seconds=1 + index % 86400),
            "serial",
            "live",
            "decoded",
            "unverified",
            False,
            None,
            float(index % 20 - 10),
            "local_reception",
            True,
        )
        for index, packet in enumerate(packets)
        for copy in range(2)
    )
    positions = tuple(
        PositionRecord(
            f"scale-position-{index}",
            node.id,
            10 + index % 100 * 0.001,
            45 + index // 100 * 0.001,
            None,
            REFERENCE_TIME - timedelta(minutes=10),
            "synthetic generated grid",
        )
        for index, node in enumerate(nodes)
    )
    links = tuple(
        LinkRecord(
            f"scale-link-{index}-{step}",
            node.id,
            nodes[(index + step) % node_count].id,
            nodes[(index + step) % node_count].id,
            source.id,
            "reported_neighbor",
            float(index % 20 - 10),
            REFERENCE_TIME - timedelta(minutes=5),
            "authored synthetic directed neighbor report",
            "serial",
        )
        for index, node in enumerate(nodes)
        for step in (1, 2)
    )
    return FixtureBatch(
        nodes,
        (source,),
        (),
        ReplayBatch(packets, receptions, positions, links, (), ((source.id, "serial"),)),
    )
