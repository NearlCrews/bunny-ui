"""Actual PostgreSQL upgrade that adds MeshCore without changing Meshtastic data."""

import json
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from alembic import command
from alembic.config import Config
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observation_codec import decode_observation
from bunnyui.domain.sources import mesh_node_id
from bunnyui.domain.workspace import TimeRange, WorkspaceQuery
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import IngestionReceiptRow, ObservationHistoryRow
from bunnyui.storage.ingestion import (
    PostgresIngestionRepository,
    ensure_ingestion_partitions,
    project_observation,
    read_ingestion,
)
from bunnyui.storage.migrations import migrate
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import NetworkRow, NodeIdentityRow
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

pytestmark = pytest.mark.integration
BEFORE, AFTER = "20261223_07", "20261223_08"
AT = datetime(2026, 12, 23, 12, tzinfo=UTC)
NETWORK, SOURCE = "prior-network", "prior-source"
SENDER, GATEWAY, KEY = 0x12345678, 0x87654321, "a1" * 32


def prior_id(label: str, *parts: str) -> str:
    """The identity rule of saved data, written out so that a changed salt fails."""
    return str(uuid5(NAMESPACE_URL, json.dumps(["hoptrellis.ingest.v1", label, *parts])))


def prior_payload(name: str) -> dict[str, Any]:
    return {
        "received_at": AT.isoformat(),
        "native_sender": SENDER,
        "native_destination": 0xFFFFFFFF,
        "packet_id": 42,
        "gateway_id": GATEWAY,
        "channel": None,
        "packet_type": "nodeinfo",
        "port": 4,
        "decode_state": "decoded_by_gateway",
        "authenticity": "broker_reported",
        "ingest_class": "live",
        "via_mqtt": False,
        "hop_start": 3,
        "hop_limit": 3,
        "rssi_dbm": -90.0,
        "snr_db": 7.5,
        "fingerprint": "a" * 64,
        "fingerprint_kind": "decoded_payload",
        "ciphertext": None,
        "node_claim": {
            "native_id": SENDER,
            "name": name,
            "short_name": None,
            "public_key": None,
            "firmware": None,
        },
        "position": None,
        "neighbors": None,
        "telemetry": [],
        "traceroute": None,
        "is_map_report": False,
        "notes": [],
        "key_id": None,
        "reported_at": None,
        "payload_bytes": 0,
        "reported_time_state": "absent",
        "connection": "mqtt",
    }


@contextmanager
def schema_at(parent: Database, revision: str) -> Generator[Database]:
    schema = "ht_meshcore_" + uuid4().hex
    with parent.session() as session:
        session.execute(text(f'CREATE SCHEMA "{schema}"'))
    isolated = Database(parent.engine.url, schema=schema)
    try:
        migrate(isolated, revision)
        yield isolated
    finally:
        isolated.dispose()
        with parent.session() as session:
            session.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))


def downgrade(database: Database) -> None:
    configuration = Config()
    configuration.set_main_option(
        "script_location", str(Path(__file__).resolve().parents[2] / "migrations")
    )
    with database.engine.begin() as connection:
        configuration.attributes["connection"] = connection
        command.downgrade(configuration, BEFORE)


def store_prior_data(database: Database) -> None:
    """Use the earlier column set, because mapped classes already have the new columns."""
    with database.session() as session:
        for statement, values in (
            (
                "INSERT INTO network_config VALUES (:network, 'Prior mesh', 'meshtastic')",
                {"network": NETWORK},
            ),
            (
                "INSERT INTO source_configuration "
                "(id, kind, network_id, revision, generation, client_id, settings) VALUES "
                "(:source, 'mqtt', :network, 1, 7, 'prior-client', CAST(:settings AS jsonb))",
                {
                    "source": SOURCE,
                    "network": NETWORK,
                    "settings": json.dumps({"name": "Prior", "enabled": True}),
                },
            ),
            (
                "INSERT INTO source_generation VALUES (:source, 7, :network, 1, :at)",
                {"source": SOURCE, "network": NETWORK, "at": AT},
            ),
            (
                "INSERT INTO source_projection VALUES "
                "(:source, 'Prior', 'meshtastic', 'unknown', CAST('[\"observe\"]' AS jsonb))",
                {"source": SOURCE},
            ),
            (
                "INSERT INTO node_projection VALUES "
                "(:node, 'Prior name', 'meshtastic', :network, :source, true)",
                {
                    "node": mesh_node_id(NETWORK, SENDER),
                    "network": NETWORK,
                    "source": SOURCE,
                },
            ),
            (
                "INSERT INTO node_identity_projection "
                "(id, network_id, native_id, identity_state, notes, metadata_at, name_at, metrics) "
                "VALUES (:node, :network, :native, 'unverified', CAST('[]' AS jsonb), :at, :at, "
                "CAST('[]' AS jsonb))",
                {
                    "node": mesh_node_id(NETWORK, SENDER),
                    "network": NETWORK,
                    "native": SENDER,
                    "at": AT,
                },
            ),
        ):
            session.execute(text(statement), values)
        ensure_ingestion_partitions(session, (AT.date(),))
        for receipt, projected in (("projected", True), ("pending", False)):
            payload = json.dumps(prior_payload("Prior name" if projected else "Pending name"))
            id = prior_id("receipt", SOURCE, receipt)
            session.execute(
                text(
                    "INSERT INTO ingestion_receipt (id, source_id, receipt_id, generation, "
                    "origin_generation, network_id, received_at, ingest_class, payload, "
                    "projected_at) VALUES (:id, :source, :receipt, 7, 7, :network, :at, 'live', "
                    "CAST(:payload AS jsonb), :projected_at)"
                ),
                {
                    "id": id,
                    "source": SOURCE,
                    "receipt": receipt,
                    "network": NETWORK,
                    "at": AT,
                    "payload": payload,
                    "projected_at": AT if projected else None,
                },
            )
            if projected:
                session.execute(
                    text(
                        "INSERT INTO observation_history (received_at, receipt_id, network_id, "
                        "source_id, native_sender, packet_id, logical_id, counts_as_traffic, "
                        "possible_replay, notes, payload) VALUES (:at, :id, :network, :source, "
                        ":sender, 42, :packet, true, false, CAST('[]' AS jsonb), "
                        "CAST(:payload AS jsonb))"
                    ),
                    {
                        "at": AT,
                        "id": id,
                        "network": NETWORK,
                        "source": SOURCE,
                        "sender": SENDER,
                        "packet": prior_id("packet", id),
                        "payload": payload,
                    },
                )


def test_upgrade_keeps_saved_meshtastic_data_and_projects_a_pending_receipt(
    database: Database,
) -> None:
    with schema_at(database, BEFORE) as candidate:
        store_prior_data(candidate)
        migrate(candidate, AFTER)
        assert candidate.schema_ready(AFTER)
        projected = prior_id("receipt", SOURCE, "projected")
        pending = prior_id("receipt", SOURCE, "pending")
        node_id = mesh_node_id(NETWORK, SENDER)
        with candidate.session() as session:
            row = session.get(ObservationHistoryRow, (AT, projected))
            assert row is not None and row.payload == prior_payload("Prior name")
            assert (row.protocol, row.native_key) == ("meshtastic", None)
            assert (row.native_sender, row.packet_id) == (SENDER, 42)
            identity = session.get(NodeIdentityRow, node_id)
            assert identity is not None and identity.native_id == SENDER
            assert (identity.protocol, identity.native_key) == ("meshtastic", None)

        # Current runtime repositories require the current schema. The intermediate
        # revision above proves that the original data format survived its upgrade.
        migrate(candidate)
        assert candidate.schema_ready()
        # A retry of a receipt saved before the upgrade is still the same receipt.
        retry = IngestionDelivery(
            SOURCE, 7, 7, NETWORK, "pending", decode_observation(prior_payload("Pending name"))
        )
        repeated = PostgresIngestionRepository(candidate).append(retry)
        assert repeated.duplicate and repeated.work_id == pending

        with candidate.session() as session:
            result = project_observation(session, {"receipt_id": pending})
        # The pending copy joins the packet whose ID was assigned before the upgrade.
        assert result["packet_id"] == prior_id("packet", projected)
        period = TimeRange(AT, AT.replace(hour=13))
        with candidate.session() as session:
            replay = read_ingestion(session, WorkspaceQuery(range=period))
            packet = prior_id("packet", projected)
            assert [row.id for row in replay.packets] == [packet]
            assert replay.packets[0].protocol == "meshtastic" and replay.packets[0].packet_id == 42
            assert {row.id for row in replay.receptions} == {projected, pending}
            gateway = mesh_node_id(NETWORK, GATEWAY)
            evidence = "gateway_reported_reception"
            assert [(row.id, row.receiver) for row in replay.links] == [
                (prior_id("gateway-link", packet, str(GATEWAY), evidence), gateway)
            ]
            node = session.get(NodeProjection, node_id)
            assert node is not None and node.name == "Pending name" and node.watched


def test_downgrade_restores_the_earlier_schema_and_refuses_to_discard_meshcore(
    database: Database,
) -> None:
    columns = text(
        "SELECT table_name, column_name, is_nullable FROM information_schema.columns "
        "WHERE table_schema = current_schema() "
        "AND table_name IN ('observation_history', 'node_identity_projection')"
    )
    constraints = text(
        "SELECT conname FROM pg_constraint WHERE contype = 'c' "
        "AND connamespace = (SELECT oid FROM pg_namespace WHERE nspname = current_schema())"
    )
    indexes = text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")

    def shape(candidate: Database) -> list[set[Any]]:
        with candidate.session() as session:
            return [
                {tuple(row) for row in session.execute(query)}
                for query in (columns, constraints, indexes)
            ]

    with schema_at(database, BEFORE) as candidate:
        store_prior_data(candidate)
        original = shape(candidate)
        migrate(candidate, AFTER)
        assert shape(candidate) != original
        downgrade(candidate)
        assert candidate.schema_ready(BEFORE) and shape(candidate) == original
        migrate(candidate, AFTER)
        with candidate.session() as session:
            session.add(NetworkRow(id="new-network", name="New", protocol="meshcore"))
        with pytest.raises(RuntimeError, match="pre-upgrade backup"):
            downgrade(candidate)
        assert candidate.schema_ready(AFTER)
        with candidate.session() as session:
            assert len(list(session.scalars(select(IngestionReceiptRow.id)))) == 2


@pytest.mark.parametrize(
    "protocol,native_sender,native_key,packet_id",
    [
        ("meshcore", 7, None, 0),
        ("meshcore", None, KEY, 42),
        ("meshtastic", 7, KEY, 42),
        ("fictional", None, None, 0),
    ],
)
def test_history_rejects_mixed_protocol_identities(
    database: Database,
    protocol: str,
    native_sender: int | None,
    native_key: str | None,
    packet_id: int,
) -> None:
    with pytest.raises(IntegrityError), database.session() as session:
        ensure_ingestion_partitions(session, (AT.date(),))
        session.add(
            ObservationHistoryRow(
                received_at=AT,
                receipt_id=str(UUID(int=1)),
                network_id=NETWORK,
                source_id=SOURCE,
                protocol=protocol,
                native_sender=native_sender,
                native_key=native_key,
                packet_id=packet_id,
                logical_id=str(UUID(int=2)),
                counts_as_traffic=False,
                possible_replay=False,
                notes=[],
                payload={},
            )
        )


@pytest.mark.parametrize(
    "protocol,native_id,native_key",
    [("meshcore", 7, KEY), ("meshcore", None, None), ("meshtastic", None, None)],
)
def test_nodes_have_exactly_one_identity_for_their_protocol(
    database: Database, protocol: str, native_id: int | None, native_key: str | None
) -> None:
    with pytest.raises(IntegrityError), database.session() as session:
        session.add(
            NodeIdentityRow(
                id="fictional-node",
                network_id=NETWORK,
                protocol=protocol,
                native_id=native_id,
                native_key=native_key,
                identity_state="unverified",
                notes=[],
                metrics=[],
            )
        )
