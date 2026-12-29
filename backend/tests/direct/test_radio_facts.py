"""What the workspace says about one radio: whose it is, how it was heard, and its power."""

from datetime import timedelta
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import TelemetryValue
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import (
    Battery,
    TimeRange,
    WorkspaceFilters,
    WorkspaceNode,
    WorkspaceQuery,
)
from bunnyui.domain.workspace_rules import heard_via
from bunnyui.services.observations import ObservationService
from bunnyui.storage.database import Database
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.projector import Projector
from bunnyui.storage.workspace_details import connected_radios
from bunnyui_fixture import fixture_batch
from bunnyui_fixture.scale import scale_batch

from backend.tests.direct.test_workspace_projection import (
    DIRECT,
    LOCAL,
    NOW,
    PEER,
    QUERY,
    append,
    observation,
    project,
    seed,
)

pytestmark = pytest.mark.integration


def nodes(database: Database, query: WorkspaceQuery = QUERY) -> dict[str, WorkspaceNode]:
    service = ObservationService(PostgresObservationRepository(database))
    return {node.id: node for node in service.workspace(query).nodes}


def test_only_the_radio_of_a_source_is_the_persons_own(database: Database) -> None:
    network, _service, direct, _broker = seed(database)
    append(database, direct, observation())
    append(database, direct, observation(native_sender=LOCAL, packet_id=101))
    project(database)
    found = nodes(database)
    own, peer = found[mesh_node_id(network, LOCAL)], found[mesh_node_id(network, PEER)]
    assert (own.own_source_id, own.native_id) == (DIRECT, f"!{LOCAL:08x}")
    assert (peer.own_source_id, peer.native_id) == (None, f"!{PEER:08x}")


def test_a_meshcore_companion_is_named_by_its_public_key(database: Database) -> None:
    _network, service, _direct, _broker = seed(database)
    network = service.create_network(
        "Fictional MeshCore", "fixture", uuid4().hex, protocol="meshcore"
    )
    key = "ab" * 32
    saved = service.save_meshcore_source(
        MeshCoreSettings(
            name="Fictional companion",
            network_id=network.id,
            source_type="companion",
            transport="tcp",
            endpoint="companion.example.invalid",
            expected_public_key=key.upper(),
        ),
        "fixture",
        uuid4().hex,
    )
    with database.session() as session:
        radios = connected_radios(session, fixture_mode=False)
    assert radios[f"meshcore:{network.id}:{key}"] == saved.id


def test_the_way_a_radio_was_heard_follows_its_receptions(database: Database) -> None:
    network, _service, direct, broker = seed(database, mqtt=True)
    assert broker is not None
    peer = mesh_node_id(network, PEER)

    def hear(
        minutes: int, id: int, source: RuntimeSource = direct, **changes: object
    ) -> WorkspaceNode:
        at = NOW + timedelta(minutes=minutes)
        append(database, source, observation(received_at=at, packet_id=id, **changes))
        project(database)
        return nodes(database)[peer]

    online = {"connection": "mqtt", "via_mqtt": True, "hop_limit": 2}
    node = hear(0, 1, broker, **online)
    assert (node.heard_via, node.heard_snr_db) == ("internet", None)
    # The signal of this copy belongs to the radio that passed it on.
    node = hear(1, 2, hop_limit=2, snr_db=9.0)
    assert (node.heard_via, node.heard_snr_db) == ("indirect", None)
    assert hear(2, 3, snr_db=4.0).heard_snr_db == 4.0
    node = hear(3, 4, snr_db=-2.0)
    assert (node.heard_via, node.heard_snr_db) == ("direct", 1.0)
    # A later copy from the internet does not undo a direct reception that is still recent.
    assert hear(4, 5, broker, **online).heard_via == "direct"
    filtered = nodes(database, WorkspaceQuery(WorkspaceFilters(connection="mqtt"), QUERY.range))
    assert filtered[peer].heard_via == "internet"


def test_an_old_direct_reception_no_longer_describes_the_radio() -> None:
    hours = {name: NOW + timedelta(hours=value) for name, value in (("old", 0), ("new", 3))}
    assert heard_via(None, None, None) is None
    assert heard_via(hours["new"], hours["old"], hours["new"]) == "indirect"
    assert heard_via(hours["new"], hours["old"], hours["old"]) == "internet"
    assert heard_via(hours["new"], hours["new"], hours["new"]) == "direct"


def test_battery_is_the_newest_power_report_before_the_end_of_the_range(
    database: Database,
) -> None:
    network, _service, direct, _broker = seed(database)
    peer = mesh_node_id(network, PEER)

    def report(minutes: int, *metrics: TelemetryValue) -> None:
        at = NOW + timedelta(minutes=minutes)
        data = observation(
            received_at=at,
            packet_id=minutes,
            packet_type="telemetry",
            port=67,
            node_claim=None,
            telemetry=metrics,
        )
        append(database, direct, data)
        project(database)

    report(1, TelemetryValue("voltage", 3.9, "V"))
    assert nodes(database)[peer].battery is None
    report(2, TelemetryValue("battery_level", 0.12, "1"))
    low = Battery(0.12, False, NOW + timedelta(minutes=2))
    assert nodes(database)[peer].battery == low
    earlier = TimeRange(QUERY.range.since, NOW + timedelta(minutes=2))
    assert nodes(database, WorkspaceQuery(range=earlier))[peer].battery is None
    report(3, TelemetryValue("external_power", 1.0, "bool"))
    assert nodes(database)[peer].battery == Battery(None, True, NOW + timedelta(minutes=3))


@pytest.mark.parametrize(
    ("scale", "radio"),
    [
        pytest.param(False, {"fixture-base": "fixture-meshtastic-radio"}, id="one-receiver"),
        pytest.param(True, {}, id="many-receivers"),
    ],
)
def test_an_authored_source_has_a_radio_only_if_one_radio_received_its_packets(
    database: Database, scale: bool, radio: dict[str, str]
) -> None:
    batch = scale_batch(10, 10) if scale else fixture_batch()
    PostgresObservationRepository(database).submit_fixture(batch, "radio-facts")
    with Projector(database) as projector:
        assert projector.run_once() == 1
    with database.session() as session:
        assert connected_radios(session, fixture_mode=True) == radio
