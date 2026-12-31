"""A fictional mesh with one radio of the person's own, which is last in ID order."""

from dataclasses import replace
from datetime import timedelta

from bunnyui.domain.observations import FixtureBatch, Node, Protocol, Source
from bunnyui.domain.workspace import REFERENCE_TIME, LinkRecord
from bunnyui_fixture.scale import scale_batch

OWN = "zz-own-radio"
OWN_SOURCE = "own-source"


def peer(index: int) -> str:
    return f"scale-node-{index:05d}"


def mesh_with_own_radio(
    node_count: int, steps: int, own_links: tuple[tuple[str, str, str], ...]
) -> FixtureBatch:
    """Link each radio to the next `steps` radios, and add links by their three nodes.

    Each own link names its transmitter, receiver, and reporter.
    """
    batch = scale_batch(node_count, 1)
    replay = batch.replay
    assert replay is not None
    link, reception = replay.links[0], replay.receptions[0]
    pairs = [
        (peer(index), peer((index + step) % node_count), peer((index + step) % node_count))
        for index in range(node_count)
        for step in range(1, steps + 1)
    ]

    def record(id: str, nodes: tuple[str, str, str], minutes: int) -> LinkRecord:
        transmitter, receiver, reporter = nodes
        at = REFERENCE_TIME - timedelta(minutes=minutes)
        return replace(
            link,
            id=id,
            transmitter=transmitter,
            receiver=receiver,
            reporter=reporter,
            observed_at=at,
        )

    return replace(
        batch,
        nodes=(
            *batch.nodes,
            Node(OWN, "Own radio", Protocol.MESHTASTIC, "scale-network", OWN_SOURCE),
        ),
        sources=(
            *batch.sources,
            Source(OWN_SOURCE, "Own source", Protocol.MESHTASTIC, "simulated", ("observe",)),
        ),
        replay=replace(
            replay,
            # Only one radio received the packets of this source, so it is the person's own.
            receptions=(
                *replay.receptions,
                replace(reception, id="own-reception", source_id=OWN_SOURCE, receiver=OWN),
            ),
            links=(
                *(record(f"link-{index}", nodes, 5) for index, nodes in enumerate(pairs)),
                *(record(f"own-{index}", nodes, 4) for index, nodes in enumerate(own_links)),
            ),
        ),
    )
