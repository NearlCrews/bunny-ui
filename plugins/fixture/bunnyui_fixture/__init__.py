"""Trusted first-party fixture adapter using only versioned public contracts."""

from datetime import UTC, datetime

from bunnyui.domain.observations import FixtureBatch, Link, Node, Protocol, Source, WorkReceipt
from bunnyui.domain.plugins import PluginManifest
from bunnyui.ports.observations import ObservationWorkPort

from bunnyui_fixture.replay import replay_batch

MANIFEST = PluginManifest(
    id="bunnyui.fixture",
    version="1.0.0",
    contract_version=1,
    configuration_schema={"type": "object", "properties": {}, "additionalProperties": False},
    capabilities=frozenset({"observe"}),
    required_permissions=frozenset({"observe:read"}),
    lifecycle=("start", "collect", "stop"),
)


def fixture_batch() -> FixtureBatch:
    """Fictional identities and observations with no real coordinates or traffic."""
    sources = (
        Source(
            "fixture-meshtastic-radio",
            "Fixture Meshtastic",
            Protocol.MESHTASTIC,
            "simulated",
            ("observe",),
        ),
        Source(
            "fixture-meshcore-companion",
            "Fixture MeshCore",
            Protocol.MESHCORE,
            "simulated",
            ("observe",),
        ),
    )
    sources += (
        Source("fixture-mqtt", "Fixture MQTT", Protocol.MESHTASTIC, "simulated", ("observe",)),
    )
    nodes = (
        Node(
            "fixture-base", "Fixture Base", Protocol.MESHTASTIC, "fixture-meshtastic", sources[0].id
        ),
        Node(
            "fixture-ridge",
            "Fixture Ridge",
            Protocol.MESHTASTIC,
            "fixture-meshtastic",
            sources[0].id,
        ),
        Node(
            "fixture-repeater",
            "Fixture Repeater",
            Protocol.MESHCORE,
            "fixture-meshcore",
            sources[1].id,
        ),
    )
    links = (
        Link(
            "fixture-ridge-to-base",
            nodes[1].id,
            nodes[0].id,
            nodes[0].id,
            sources[0].id,
            "reported_neighbor",
            7.5,
            datetime(2026, 12, 23, tzinfo=UTC),
        ),
    )
    return FixtureBatch(nodes, sources, links, replay_batch())


class FixtureAdapter:
    manifest = MANIFEST

    def __init__(self) -> None:
        self._sink: ObservationWorkPort | None = None

    def start(self, sink: ObservationWorkPort) -> None:
        if self._sink is not None:
            raise RuntimeError("fixture adapter is already started")
        self._sink = sink

    def collect(self) -> WorkReceipt:
        if self._sink is None:
            raise RuntimeError("fixture adapter is not started")
        return self._sink.submit_fixture(fixture_batch(), "hoptrellis.fixture:initial:v2")

    def stop(self) -> None:
        self._sink = None
