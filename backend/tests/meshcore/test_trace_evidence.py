"""A trace path holds signal samples, so it never shows that a reception was direct."""

import asyncio

import pytest
from bunnyui.domain.ingestion import MeshObservation
from bunnyui.domain.workspace import WorkspaceFilters
from bunnyui.storage.database import Database
from bunnyui_meshcore.codec import decode_packet

from backend.tests.meshcore.test_projection import (
    COMPANION_KEY,
    NOW,
    apply,
    delivery,
    node,
    seed,
    stored_nodes,
    workspace,
)


def flood_trace(path: bytes) -> MeshObservation:
    raw = bytes([9 << 2 | 1, len(path)]) + path + bytes(9) + b"\x01\x02"
    result = asyncio.run(
        decode_packet(
            raw, NOW, gateway_key=COMPANION_KEY, connection="tcp", snr_db=7.5, rssi_dbm=-90.0
        )
    )
    assert result.observation is not None and result.reason is None
    return result.observation


@pytest.mark.integration
@pytest.mark.parametrize("path", [b"\x10\x20", b""])
def test_flood_trace_is_counted_without_claiming_a_direct_reception(
    database: Database, path: bytes
) -> None:
    value = flood_trace(path)
    # The adapter reports no references, whether or not the raw path was empty.
    assert (value.packet_type, value.route_type, value.path_refs) == ("trace", 1, ())
    assert "trace_path_holds_signal_samples" in value.notes
    repository = seed(database)
    apply(database, repository, delivery("trace", value))
    result = workspace(database)
    assert (result.statistics.logical_packets, result.statistics.receptions) == (1, 1)
    assert result.statistics.link_samples == 0 and result.links == ()
    (traffic,) = result.traffic
    assert traffic.sender.startswith("unresolved:") and traffic.counts_as_traffic
    (copy,) = traffic.receptions
    assert (copy.evidence, copy.receiver) == ("relayed_reception", node(COMPANION_KEY))
    assert (copy.snr_db, copy.rssi_dbm) == (7.5, -90.0)
    assert stored_nodes(database) == {node(COMPANION_KEY)}
    assert workspace(database, WorkspaceFilters(evidence="local_reception")).traffic == ()
    relayed = workspace(database, WorkspaceFilters(evidence="relayed_reception"))
    assert len(relayed.traffic) == 1
