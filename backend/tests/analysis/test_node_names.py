"""Every name that a node reported is known to the filter, also a short or an earlier one."""

from collections.abc import Callable, Iterable
from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, NodeClaim
from bunnyui.domain.outbound import Aliases, Catalog, filter_text, require_clean
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.analysis_names import read_names
from bunnyui.storage.database import Database
from bunnyui.storage.identity_tables import NodeNameRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.node_names import MAX_NAMES, remember_names
from bunnyui.storage.source_tables import NodeIdentityRow
from sqlalchemy import delete, select

from backend.tests.analysis.test_mesh_facts import install, links
from backend.tests.data.test_migrations import empty_schema
from backend.tests.history_api.support import install_fixture
from backend.tests.meshcore import test_projection as meshcore
from backend.tests.mqtt import test_ingestion as mqtt

pytestmark = pytest.mark.integration
NATIVE = 0x12345678
NODE = mesh_node_id("fictional-network", NATIVE)
HOUR = timedelta(hours=1)


def stored(database: Database, node: str) -> set[tuple[str, bool]]:
    with database.session() as session:
        rows = session.scalars(select(NodeNameRow).where(NodeNameRow.node_id == node))
        return {(row.name, row.short) for row in rows}


def filtered(database: Database, text: str) -> str:
    with database.session() as session:
        catalog = Catalog(read_names(session))
    aliases = Aliases()
    found = filter_text(text, catalog, aliases, typed=True)
    require_clean([found.text], catalog, aliases)
    return found.text


def reports(*items: tuple[float, str, str | None, str]) -> Iterable[tuple[str, IngestionDelivery]]:
    for index, (hour, name, short, kind) in enumerate(items):
        yield (
            name,
            mqtt.delivery(
                f"report-{index}",
                replace(
                    mqtt.observation(mqtt.NOW + hour * HOUR),
                    packet_id=100 + index,
                    packet_type="nodeinfo",
                    ingest_class=kind,
                    node_claim=NodeClaim(NATIVE, name, short),
                    fingerprint=f"{index:064x}",
                ),
            ),
        )


def test_short_and_earlier_names_of_a_node_have_its_alias(database: Database) -> None:
    repository = mqtt.seed(database)
    for _, item in reports(
        (0, "Hollow Creek", "HCRK", "live"),
        (2, "HC-1", "HC", "live"),
        # Neither one becomes the present name: one is only cached, and one arrives late.
        (3, "Cached Creek", None, "retained"),
        (1, "Late Creek", "LATE", "live"),
    ):
        mqtt.apply(database, repository, item)
    with database.session() as session:
        assert session.get_one(NodeProjection, NODE).name == "HC-1"
    assert stored(database, NODE) == {
        ("Hollow Creek", False),
        ("HCRK", True),
        ("HC-1", False),
        ("HC", True),
        ("Cached Creek", False),
        ("Late Creek", False),
        ("LATE", True),
    }
    assert filtered(database, "Is HCRK, HC, Late creek, or cached-creek now HC 1?") == (
        "Is Node-1, Node-1, Node-1, or Node-1 now Node-1?"
    )


def test_a_repeated_packet_still_teaches_a_name(database: Database) -> None:
    repository = mqtt.seed(database)
    first = replace(
        mqtt.observation(), packet_type="nodeinfo", node_claim=NodeClaim(NATIVE, None, "HCRK")
    )
    mqtt.apply(database, repository, mqtt.delivery("first", first))
    again = replace(
        first,
        received_at=mqtt.NOW + timedelta(minutes=30),
        node_claim=NodeClaim(NATIVE, "Hollow Creek", "HCRK"),
    )
    result = mqtt.apply(database, repository, mqtt.delivery("again", again))
    assert result["possible_replay"] is True
    assert stored(database, NODE) == {("HCRK", True), ("Hollow Creek", False)}


@pytest.mark.parametrize("make", [meshcore.advert, None], ids=["advert", "contact"])
def test_meshcore_names_are_kept(
    database: Database, make: Callable[..., mqtt.MeshObservation] | None
) -> None:
    repository = meshcore.seed(database)
    for hour, name in enumerate(("Old Weir", "New Weir")):
        at = meshcore.NOW + hour * HOUR
        item = make(at, name, "bd"[hour]) if make is not None else meshcore.contact(at, name)
        if make is None:
            item = replace(item, fingerprint="bd"[hour] * 64)
        meshcore.apply(database, repository, meshcore.delivery(name, item))
    assert stored(database, meshcore.node(meshcore.SENDER)) == {
        ("Old Weir", False),
        ("New Weir", False),
    }
    assert filtered(database, "Is Old Weir the New Weir?") == "Is Node-1 the Node-1?"


def test_names_are_bounded_and_leave_with_their_node(database: Database) -> None:
    install(database, *links(1, 1, 4.0))
    with database.session() as session:
        node = session.scalars(select(NodeProjection.id).order_by(NodeProjection.id)).first()
        assert node is not None
        for index in range(MAX_NAMES + 5):
            remember_names(session, node, mqtt.NOW + index * HOUR, f"Name {index}")
            session.flush()
        # A late report of an old name does not push out a later one.
        remember_names(session, node, mqtt.NOW, "Name 0", "OLD")
    assert stored(database, node) == {(f"Name {index}", False) for index in range(5, MAX_NAMES + 5)}
    with database.session() as session:
        session.add(
            NodeProjection(
                id="gone",
                name="Gone",
                protocol="meshtastic",
                network_id=session.get_one(NodeProjection, node).network_id,
                source_id=session.get_one(NodeProjection, node).source_id,
                watched=False,
            )
        )
        session.flush()
        remember_names(session, "gone", mqtt.NOW, "Gone", "GONE")
        session.flush()
        session.execute(delete(NodeProjection).where(NodeProjection.id == "gone"))
    assert stored(database, "gone") == set()


def test_the_replay_and_an_existing_database_start_with_the_present_names(
    database: Database,
) -> None:
    install_fixture(database)
    with database.session() as session:
        present = {
            (id, name)
            for id, name in session.execute(select(NodeProjection.id, NodeProjection.name))
        }
        known = {
            (id, name)
            for id, name in session.execute(select(NodeNameRow.node_id, NodeNameRow.name))
        }
        assert present and known == present
    with empty_schema(database) as (candidate, _schema):
        migrate(candidate, "20261225_19")
        install(candidate, *links(1, 1, 4.0))
        migrate(candidate)
        with candidate.session() as session:
            session.add(
                NodeIdentityRow(
                    id=session.scalars(
                        select(NodeProjection.id).where(NodeProjection.name == "Ridge")
                    ).one(),
                    network_id="fictional",
                    native_id=NATIVE,
                    identity_state="unverified",
                    notes=[],
                    metrics=[],
                )
            )
            node = session.scalars(select(NodeProjection).where(NodeProjection.name == "Ridge"))
            node.one().name = "Summit"
        assert filtered(candidate, "Is Ridge now Summit?") == "Is Node-1 now Node-1?"
