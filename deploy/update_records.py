"""Add fictional traffic to an installation with the code of its own version.

This runs in a container with the image of the installation, and signs in as the owner of the
database. It opens no connection to a radio. Version 0.1.4 and later have everything it imports.
"""

import json
import sys
from datetime import timedelta
from typing import Any
from uuid import uuid4

from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    ReceivedMessage,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.messages import ConversationKey
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceHealth
from bunnyui.runtime.config import read_secret_file
from bunnyui.storage.database import Database
from bunnyui.storage.ingestion import PostgresIngestionRepository
from bunnyui.storage.message_ingestion import lock_conversation
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceConfigurationRow
from sqlalchemy import func, select, text
from sqlalchemy.engine import URL

EVERYONE = 0xFFFFFFFF
FIRST_NODE = 0x0B000000
BROADCAST_CHANNELS = ("Fictional", "Second")


def connect() -> Database:
    password = read_secret_file("/run/secrets/database_password")
    return Database(
        URL.create("postgresql+psycopg", "bunnyui", password, "database", 5432, "bunnyui")
    )


def packet(number: int, nodes: int, radio: int) -> dict[str, Any]:
    """Describe one packet. Every eighth one is a message."""
    sender = FIRST_NODE + 1 + (number * 7) % nodes
    other = FIRST_NODE + 1 + (number * 11 + 3) % nodes
    kind = number % 8
    if number < nodes:
        sender = FIRST_NODE + 1 + number
        return {
            "sender": sender,
            "port": 4,
            "packet_type": "nodeinfo",
            "node_claim": NodeClaim(
                sender, f"Fictional station {number}", f"F{number:03d}"[-4:], sender.to_bytes(32)
            ),
        }
    if kind in (0, 1):
        direct = number % 40 == 0
        return {
            "sender": sender,
            "port": 1,
            "packet_type": "text",
            "destination": radio if direct else EVERYONE,
            "channel_index": number % 2 if not direct else 0,
            "message": ReceivedMessage(
                number % 2 if not direct else 0,
                "👍" if number % 64 == 9 else f"Fictional message {number}, with ünïcode",
                direct=direct,
                reply_to=number - 8 if number % 64 == 9 else None,
                tapback=number % 64 == 9,
                verified=direct,
            ),
        }
    if kind == 2:
        latitude, longitude = 10 + (sender % 97) / 100, 20 + (sender % 89) / 100
        return {
            "sender": sender,
            "port": 3,
            "packet_type": "position",
            "position": PositionSample(latitude, longitude, 16),
        }
    if kind == 3:
        entries = tuple(
            NeighborEntry(FIRST_NODE + 1 + (number + step) % nodes, 1.5 * step)
            for step in range(1, 4)
        )
        report = NeighborReport(sender, entries, 900)
        return {
            "sender": sender,
            "port": 71,
            "packet_type": "neighborinfo",
            "neighbors": report,
        }
    if kind == 4:
        route = RouteReport((other,), (4.5, 2.25), (other,), (3.5, -1.0), number)
        return {
            "sender": sender,
            "port": 70,
            "packet_type": "traceroute",
            "destination": radio,
            "traceroute": route,
        }
    values = (
        TelemetryValue("battery_level", float(20 + number % 80), "%"),
        TelemetryValue("temperature", 280 + number % 20 + 0.25, "K"),
    )
    return {"sender": sender, "port": 67, "packet_type": "telemetry", "telemetry": values}


def admit(database: Database, source_id: str, count: int, nodes: int, days: float) -> None:
    """Admit the packets through the code that the connectors use."""
    with database.session() as session:
        source = session.get(SourceConfigurationRow, source_id)
        assert source is not None
        generation, network = source.generation, source.network_id
        radio = int(str(source.settings["expected_node_id"])[1:], 16)
        for channel in BROADCAST_CHANNELS[:1]:
            key = ConversationKey.for_channel(network, channel)
            lock_conversation(session, key, utc_now()).store_text = True
        start = session.scalar(text("SELECT count(*) FROM ingestion_receipt")) or 0
    repository = PostgresIngestionRepository(database)
    now = utc_now() - timedelta(seconds=30)
    for number in range(start, start + count):
        values = packet(number, nodes, radio)
        age = timedelta(days=days) * (start + count - number) / max(count, 1)
        observation = MeshObservation(
            received_at=now - age,
            native_sender=values.pop("sender"),
            native_destination=values.pop("destination", EVERYONE),
            packet_id=1000 + number,
            gateway_id=radio,
            channel=BROADCAST_CHANNELS[int(values.pop("channel_index", 0))],
            decode_state="decoded_by_radio",
            authenticity="unverified",
            ingest_class="live",
            via_mqtt=False,
            hop_start=3,
            hop_limit=3 - number % 3,
            rssi_dbm=-80.0 - number % 30,
            snr_db=5.0 - number % 7,
            fingerprint=f"{number:064x}",
            fingerprint_kind="decrypted",
            connection="tcp",
            **values,
        )
        repository.append(
            IngestionDelivery(source_id, generation, generation, network, uuid4().hex, observation)
        )


def connected(database: Database, source_id: str) -> None:
    """Report a radio that is there, so that the app accepts something to send."""
    runtime = SourceRuntimeRepository(database)
    with database.session() as session:
        source = session.get(SourceConfigurationRow, source_id)
        assert source is not None
        revision = source.revision
        node = str(source.settings["expected_node_id"])
    started = runtime.start_generation(source_id, revision)
    now = utc_now()
    runtime.health(
        started,
        SourceHealth(
            state="connected",
            last_received_at=now,
            radio_node_id=node,
            radio_hop_limit=3,
            radio_tx_enabled=True,
            radio_channel_indices=(0, 1),
            radio_channel_names=dict(zip("01", BROADCAST_CHANNELS, strict=True)),
            radio_modem_preset="LongFast",
            radio_verified_at=now,
        ),
    )


def main() -> None:
    request = json.load(sys.stdin)
    database = connect()
    source_id = request["source_id"]
    if request["action"] == "connect":
        connected(database, source_id)
    elif request["action"] == "admit":
        admit(database, source_id, request["count"], request["nodes"], request["days"])
    with database.session() as session:
        receipts = session.scalar(select(func.count()).select_from(text("ingestion_receipt")))
    print(json.dumps({"receipts": receipts}))
    database.dispose()


if __name__ == "__main__":
    main()
