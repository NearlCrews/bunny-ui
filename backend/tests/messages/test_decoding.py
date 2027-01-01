"""Decode packets that were stored before their channel key was added."""

import base64
from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.ingestion import ChannelKey, IngestionDelivery, MeshObservation
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.secrets import SecretBinding
from bunnyui.runtime import decoding_worker
from bunnyui.runtime.config import Config
from bunnyui.runtime.decoding_worker import DecodingWorker
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretSealer
from bunnyui.services.decoding import DecodingService
from bunnyui.services.messages import MessageService
from bunnyui.storage import decoding
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.decoding import PostgresDecodingRepository
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.message_ingestion import conversation_id, lock_conversation
from bunnyui.storage.message_maintenance import sweep_messages
from bunnyui.storage.message_tables import DecodedPacketRow, DecodingJobRow
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.models import CommittedWork
from bunnyui.storage.rule_tables import RuleSignalRow
from bunnyui.storage.source_tables import ChannelRow
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
from sqlalchemy import select, text

from backend.tests.api.owner import owner_client
from backend.tests.messages.support import (
    CHANNEL,
    CHANNEL_ID,
    DIRECT_ID,
    KEY,
    SENTINEL,
    Api,
    beside_a_batch,
    direct_key,
    hear,
    messages,
    store_channel,
    tables_with,
    texts,
)
from backend.tests.mqtt.test_decoder import encrypt
from backend.tests.rules.bench import (
    BROKER,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench

pytestmark = pytest.mark.integration
SECRET = ChannelKey(CHANNEL, bytes(range(1, 33)), "channel-one")
BROADCAST = 0xFFFFFFFF


@dataclass
class Later(Api):
    """An owner who adds a channel key after packets arrived, and the job that uses it."""

    worker: DecodingWorker
    sealer: HpkeSecretSealer

    def add_key(self, key: ChannelKey = SECRET, *, revision: int = 1) -> None:
        sealed = self.sealer.seal(key.key, SecretBinding("channel_key", "channel", key.id))
        self.bench.edit(
            lambda session: (
                session.merge(
                    ChannelRow(
                        id=key.id,
                        network_id=NETWORK,
                        name=key.name,
                        mode=key.mode,
                        revision=revision,
                        secret_key_id=sealed.key_id,
                        secret_ciphertext=sealed.ciphertext,
                    )
                )
                and None
            )
        )

    def overhear(
        self,
        body: str | bytes = SENTINEL,
        source: str = RADIO_A,
        *,
        packet_id: int = 9001,
        to: int = BROADCAST,
        key: ChannelKey = SECRET,
        port: portnums_pb2.PortNum = portnums_pb2.TEXT_MESSAGE_APP,
        received_at: datetime | None = None,
        **changes: Any,
    ) -> MeshObservation:
        """Receive one packet that nothing here can read."""
        packet = mesh_pb2.MeshPacket(to=to, id=packet_id, hop_start=3, hop_limit=2)
        setattr(packet, "from", SENDER)
        packet.decoded.portnum = port
        packet.decoded.payload = body.encode() if isinstance(body, str) else body
        packet.decoded.bitfield = 1
        radio = source in RADIO_NODES
        seen = decode_packet(
            encrypt(packet, key),
            received_at or self.bench.clock.now,
            receiver_id=RADIO_NODES.get(source, 0x0C000001),
            channel=None if radio else key.name,
            decoded_by_radio=radio,
        ).observation
        assert seen is not None and seen.decode_state == "encrypted_no_matching_key"
        seen = replace(seen, connection="direct" if radio else "mqtt", **changes)
        self.bench.ingestion.append(IngestionDelivery(source, 1, 1, NETWORK, uuid4().hex, seen))
        self.bench.project()
        return seen

    def start(self, **changes: Any) -> dict[str, Any]:
        now = self.bench.clock.now
        value = {
            "channel_id": SECRET.id,
            "since": (now - timedelta(days=89)).isoformat(),
            "until": (now + timedelta(seconds=1)).isoformat(),
            **changes,
        }
        response = self.call("POST", "/decoding-jobs", value)
        assert response.status_code == 202, response.text
        return response.json()

    def job(self, id: str) -> dict[str, Any]:
        return next(item for item in self.get("/decoding-jobs")["jobs"] if item["id"] == id)

    def decode(self, **changes: Any) -> dict[str, Any]:
        """Run one job to its end, then let the projector do whatever it caused."""
        id = self.start(**changes)["id"]
        while self.worker.run_once():
            pass
        self.bench.project()
        return self.job(id)

    def shown(self, id: str = CHANNEL_ID) -> list[dict[str, Any]]:
        return self.get(f"/conversations/{id}/messages")["messages"]


@pytest.fixture
def later(bench: RuleBench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Later]:
    monkeypatch.setattr(decoding_worker, "utc_now", bench.clock)
    private = X25519PrivateKey.generate()

    def secret(name: str, value: bytes) -> Path:
        path = tmp_path / name
        path.write_bytes(base64.b64encode(value))
        path.chmod(0o600)
        return path

    config = Config(
        bench.database.engine.url,
        "unused",
        fixture_mode=False,
        master_private_key_file=secret("master", private.private_bytes_raw()),
        observation_fingerprint_key_file=secret("fingerprint", bytes(range(32))),
    )
    service = MessageService(
        PostgresMessageRepository(bench.database, bench.clock), bench.commands, bench.clock
    )
    jobs = DecodingService(PostgresDecodingRepository(bench.database, bench.clock), bench.clock)
    with owner_client(bench.database, message_service=service, decoding_service=jobs) as client:
        yield Later(
            client,
            bench,
            DecodingWorker(config, bench.database, lambda: True),
            HpkeSecretSealer(config.master_key_id, private.public_key().public_bytes_raw()),
        )


def history(bench: RuleBench) -> list[dict[str, Any]]:
    with bench.session() as session:
        return [
            dict(row)
            for row in session.execute(
                select(ObservationHistoryRow.__table__).order_by(
                    ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id
                )
            ).mappings()
        ]


def test_a_later_key_shows_the_message_with_its_job_and_changes_no_packet(later: Later) -> None:
    store_channel(later.bench)
    later.overhear()
    assert later.shown() == []
    before = history(later.bench)
    later.add_key(revision=3)
    job = later.decode()
    assert (job["state"], job["examined"], job["decoded"], job["messages"]) == ("finished", 1, 1, 1)
    (message,) = later.shown()
    assert (message["text"], message["origin"]) == (SENTINEL, "decoding")
    assert message["decoding"] == {
        "job_id": job["id"],
        "channel_id": SECRET.id,
        "key_revision": 3,
        "at": message["decoding"]["at"],
    }
    assert history(later.bench) == before
    with later.bench.session() as session:
        packet = session.scalars(select(DecodedPacketRow)).one()
        assert (packet.job_id, packet.channel_id, packet.key_revision, packet.packet_type) == (
            job["id"],
            SECRET.id,
            3,
            "text_message",
        )
    # It is old news, not something that waits to be read.
    assert later.conversation(CHANNEL_ID)["unread"] == 0


def test_text_that_a_job_supplies_is_never_unread(later: Later) -> None:
    # The channel stored nothing when one radio read the packet and another could not.
    store_channel(later.bench, enabled=False)
    hear(later.bench)
    later.overhear(source=RADIO_B)
    store_channel(later.bench)
    later.add_key()
    assert later.decode()["messages"] == 1
    (message,) = later.shown()
    assert message["text"] == SENTINEL and message["decoding"] is not None
    assert later.conversation(CHANNEL_ID)["unread"] == 0


def test_a_job_never_deadlocks_with_the_projector(later: Later) -> None:
    bench = later.bench
    hear(bench, packet_id=9100)
    hear(bench, packet_id=9101, direct_to=RADIO_NODES[RADIO_A])
    later.overhear(to=RADIO_NODES[RADIO_A], received_at=bench.clock.now - timedelta(seconds=9))
    later.overhear(packet_id=9002, received_at=bench.clock.now - timedelta(seconds=5))
    later.add_key()
    id = later.start()["id"]
    # The batch of the projector wants the two conversations in the opposite order.
    beside_a_batch(
        bench,
        lambda session: lock_conversation(session, KEY, bench.clock.now),
        lambda session: lock_conversation(session, direct_key(), bench.clock.now),
        later.worker.run_once,
    )
    while later.worker.run_once():
        pass
    assert (later.job(id)["state"], later.job(id)["decoded"]) == ("finished", 2)


def test_a_second_run_creates_nothing_twice(later: Later) -> None:
    store_channel(later.bench)
    later.overhear()
    later.overhear(source=RADIO_B)
    later.overhear(source=BROKER)
    later.add_key()
    first = later.decode()
    assert (first["examined"], first["decoded"], first["messages"]) == (3, 3, 1)
    shown = later.shown()
    assert len(shown) == 1 and len(shown[0]["receptions"]) == 3
    second = later.decode()
    assert (second["examined"], second["decoded"], second["messages"]) == (3, 0, 0)
    assert later.shown() == shown


def test_a_job_replaces_a_text_with_the_one_that_was_received_first(later: Later) -> None:
    store_channel(later.bench)
    received = later.bench.clock.now
    later.overhear("Another text")
    later.add_key()
    later.decode()
    assert later.texts(CHANNEL_ID) == ["Another text"]
    earlier = received - timedelta(seconds=5)
    later.overhear("The first text", RADIO_B, received_at=earlier)
    replacing = later.decode()
    (message,) = later.shown()
    assert message["text"] == "The first text"
    assert replacing["messages"] == 1 and message["decoding"]["job_id"] == replacing["id"]


def test_decoding_a_conflict_replaces_unread_text_and_records_its_job(later: Later) -> None:
    store_channel(later.bench)
    earlier = later.bench.clock.now - timedelta(seconds=5)
    later.overhear("Earlier", RADIO_B, received_at=earlier)
    kind = HmacObservationFingerprinter(bytes(range(32)), "observation-v1").kind
    hear(later.bench, body="Later", fingerprint_kind=kind)
    assert later.conversation(CHANNEL_ID)["unread"] == 1
    later.add_key()
    job = later.decode()
    (message,) = later.shown()
    assert message["text"] == "Earlier" and message["conflicting"]
    assert message["decoding"]["job_id"] == job["id"] and job["messages"] == 1
    assert later.conversation(CHANNEL_ID)["unread"] == 0


def test_packets_before_migration_18_require_a_matching_channel_name(later: Later) -> None:
    store_channel(later.bench)
    later.overhear(source=BROKER, channel_hash=None)
    later.overhear(source=RADIO_A, packet_id=9002, channel_hash=None)
    later.overhear(source=BROKER, packet_id=9003, channel_hash=None, channel="Another")
    before = history(later.bench)
    assert all("channel_hash" not in row["payload"] for row in before)
    later.add_key()
    job = later.decode()
    assert (job["examined"], job["decoded"], job["messages"]) == (3, 1, 1)
    assert [row.packet_id for row in messages(later.bench)] == [9001]
    assert history(later.bench) == before


def test_text_follows_the_choice_of_the_channel(later: Later) -> None:
    store_channel(later.bench, enabled=False)
    later.overhear()
    later.add_key()
    later.decode()
    assert [item["text_state"] for item in later.shown()] == ["not_stored"]
    assert tables_with(later.bench, SENTINEL) == set()
    # A run after the owner turned storage on can still supply it.
    store_channel(later.bench)
    job = later.decode()
    assert (job["decoded"], job["messages"]) == (0, 1)
    assert later.texts(CHANNEL_ID) == [SENTINEL]


def test_deleted_text_does_not_return(later: Later) -> None:
    store_channel(later.bench)
    later.overhear()
    later.bench.clock.advance(5)
    assert later.call("DELETE", f"/conversations/{CHANNEL_ID}/text").status_code == 204
    later.add_key()
    later.decode()
    assert [item["text_state"] for item in later.shown()] == ["deleted"]
    hear(later.bench, BROKER)
    assert later.texts(CHANNEL_ID) == [None]
    # A message that was decoded, deleted, and then decoded again.
    later.bench.clock.advance(5)
    later.overhear(packet_id=9002)
    later.decode()
    newest = later.shown()[0]
    assert newest["text"] == SENTINEL
    assert later.call("DELETE", f"/messages/{newest['id']}/text").status_code == 204
    later.decode()
    assert later.texts(CHANNEL_ID) == [None, None]
    assert tables_with(later.bench, SENTINEL) == set()


def test_decoding_an_earlier_copy_removes_text_that_was_stored_too_late(later: Later) -> None:
    store_channel(later.bench)
    later.overhear(source=RADIO_B)
    later.bench.clock.advance(5)
    assert later.call("DELETE", f"/conversations/{CHANNEL_ID}/text").status_code == 204
    later.bench.clock.advance(5)
    hear(later.bench)
    assert later.texts(CHANNEL_ID) == [SENTINEL]
    later.add_key()
    assert later.decode()["decoded"] == 1
    assert [item["text_state"] for item in later.shown()] == ["deleted"]
    assert tables_with(later.bench, SENTINEL) == set()


def test_old_text_stays_expired(later: Later) -> None:
    store_channel(later.bench)
    later.overhear()
    later.bench.clock.advance(31 * 86400)
    later.add_key()
    assert later.decode()["decoded"] == 1
    assert [item["text_state"] for item in later.shown()] == ["expired"]
    hear(later.bench, BROKER)
    assert later.texts(CHANNEL_ID) == [None]
    assert tables_with(later.bench, SENTINEL) == set()


def test_no_rule_reacts_and_nothing_is_sent(later: Later) -> None:
    store_channel(later.bench)
    stored = later.bench.enable()
    # The rule answers this word when a radio could read it.
    hear(later.bench, body="ping", packet_id=8001)
    later.bench.settle()
    assert len(later.bench.runs(stored)) == 1
    commands = later.bench.count(CommandRow)
    later.overhear("ping")
    later.bench.settle()
    signals = later.bench.count(RuleSignalRow)
    with later.bench.session() as session:
        work = list(session.scalars(select(CommittedWork.id)))
    later.add_key()
    assert later.decode()["messages"] == 1
    later.bench.settle()
    assert len(later.bench.runs(stored)) == 1
    assert later.bench.count(CommandRow) == commands
    assert later.bench.count(RuleSignalRow) == signals
    with later.bench.session() as session:
        added = set(
            session.scalars(select(CommittedWork.kind).where(CommittedWork.id.not_in(work)))
        )
    assert added <= {"messages.changed"}


def test_a_readable_copy_and_a_decoded_one_are_one_message(later: Later) -> None:
    store_channel(later.bench)
    hear(later.bench)
    later.overhear(source=RADIO_B)
    later.add_key()
    job = later.decode()
    # The other radio already supplied everything, so this is not a later decoding.
    assert (job["decoded"], job["messages"]) == (1, 0)
    (message,) = later.shown()
    assert (message["origin"], message["decoding"], len(message["receptions"])) == (
        "radio",
        None,
        2,
    )


def test_direct_messages_and_other_packets(later: Later) -> None:
    later.overhear(to=RADIO_NODES[RADIO_A])
    later.overhear("Between two others", to=0x0B000009, packet_id=9002)
    later.overhear(b"\x0d\x00\x00\x00\x00", packet_id=9003, port=portnums_pb2.POSITION_APP)
    later.add_key()
    job = later.decode()
    assert (job["examined"], job["decoded"], job["messages"]) == (3, 3, 1)
    assert later.texts(DIRECT_ID) == [SENTINEL]
    assert tables_with(later.bench, "Between two others") == set()
    assert messages(later.bench, KEY) == [] and len(messages(later.bench, direct_key())) == 1


@pytest.mark.parametrize("source", [RADIO_A, BROKER])
def test_a_key_that_does_not_fit_decodes_nothing(later: Later, source: str) -> None:
    store_channel(later.bench)
    # The same name and the same hash, so only the content can tell the keys apart.
    swapped = bytes([SECRET.key[1], SECRET.key[0], *SECRET.key[2:]])
    for index in range(40):
        later.overhear(source=source, packet_id=9100 + index, key=replace(SECRET, key=swapped))
    later.add_key()
    job = later.decode()
    assert (job["examined"], job["decoded"]) == (40, 0)
    assert later.shown() == []


def test_a_job_stops_and_continues_where_it_was(
    later: Later, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(decoding, "MAX_ATTEMPTS", 2)
    store_channel(later.bench)
    for index in range(5):
        later.overhear(f"Fictional {index}", packet_id=9200 + index)
        later.bench.clock.advance(1)
    later.add_key()
    id = later.start()["id"]
    assert later.call("POST", "/decoding-jobs", None).status_code == 422
    again = {
        "channel_id": SECRET.id,
        "since": (later.bench.clock.now - timedelta(days=1)).isoformat(),
        "until": later.bench.clock.now.isoformat(),
    }
    refused = later.call("POST", "/decoding-jobs", again)
    assert (refused.status_code, refused.json()["code"]) == (409, "decoding_already_running")
    assert later.worker.run_once()
    stopped = later.call("POST", f"/decoding-jobs/{id}/stop").json()
    assert (stopped["state"], stopped["decoded"]) == ("stopped", 2)
    assert not later.worker.run_once()
    assert later.call("POST", f"/decoding-jobs/{id}/continue").json()["state"] == "running"
    while later.worker.run_once():
        pass
    assert (later.job(id)["state"], later.job(id)["examined"]) == ("finished", 5)
    assert texts(later.bench) == [f"Fictional {index}" for index in range(5)]
    finished = later.call("POST", f"/decoding-jobs/{id}/continue")
    assert (finished.status_code, finished.json()["code"]) == (409, "decoding_job_finished")


def test_a_changed_or_unreadable_key_ends_the_job(later: Later, tmp_path: Path) -> None:
    later.overhear()
    later.add_key()
    id = later.start()["id"]
    later.add_key(revision=2)
    assert later.worker.run_once()
    assert (later.job(id)["state"], later.job(id)["code"]) == ("failed", "channel_key_changed")
    refused = later.call("POST", f"/decoding-jobs/{id}/continue")
    assert (refused.status_code, refused.json()["code"]) == (409, "channel_key_changed")
    (tmp_path / "master").unlink()
    failed = later.decode()
    assert (failed["state"], failed["code"]) == ("failed", "channel_key_unavailable")


def test_an_exact_retry_starts_one_job(later: Later) -> None:
    later.add_key()
    now = later.bench.clock.now
    value = {
        "channel_id": SECRET.id,
        "since": (now - timedelta(days=1)).isoformat(),
        "until": now.isoformat(),
    }
    request = str(uuid4())
    first = later.call("POST", "/decoding-jobs", value, key=request)
    second = later.call("POST", "/decoding-jobs", value, key=request)
    assert first.json()["id"] == second.json()["id"]
    assert later.bench.count(DecodingJobRow) == 1


def test_only_an_administrator_who_can_read_messages_decodes(later: Later) -> None:
    later.add_key()
    for scopes in (("messages:read", "observe:read"), ("admin",)):
        headers = later.credential(*scopes)
        for method, path in (
            ("GET", "/decoding-jobs"),
            ("POST", "/decoding-jobs/any/stop"),
            ("POST", "/decoding-jobs/any/continue"),
        ):
            assert later.call(method, path, headers=headers).status_code == 403
    headers = later.credential("admin", "messages:read")
    assert later.call("GET", "/decoding-jobs", headers=headers).json() == {"jobs": []}


@pytest.mark.parametrize(
    ("since", "until"), [(0, -1), (1, 2), (-91, 0)], ids=["backwards", "future", "too long"]
)
def test_the_range_is_bounded(later: Later, since: int, until: int) -> None:
    later.add_key()
    now = later.bench.clock.now
    value = {
        "channel_id": SECRET.id,
        "since": (now + timedelta(days=since)).isoformat(),
        "until": (now + timedelta(days=until)).isoformat(),
    }
    response = later.call("POST", "/decoding-jobs", value)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_decoding_range")


@pytest.mark.parametrize(
    ("since", "until"),
    [
        ("0001-01-01T00:00:00+01:00", "0001-01-02T00:00:00Z"),
        ("9999-12-30T00:00:00Z", "9999-12-31T23:59:59-01:00"),
        ("9999-12-30T00:00:00Z", "9999-12-31T00:00:00Z"),
    ],
)
def test_unrepresentable_or_future_decoding_ranges(later: Later, since: str, until: str) -> None:
    value = {"channel_id": SECRET.id, "since": since, "until": until}
    response = later.call("POST", "/decoding-jobs", value)
    assert (response.status_code, response.json()["code"]) == (422, "invalid_decoding_range")


def test_decoding_records_expire_with_their_packets(later: Later) -> None:
    later.overhear()
    later.add_key()
    later.decode()
    later.bench.clock.advance(91 * 86400)
    with later.bench.session() as session:
        sweep_messages(session, later.bench.clock.now)
    assert later.bench.count(DecodedPacketRow) == later.bench.count(DecodingJobRow) == 0


def test_only_an_opaque_packet_stores_its_channel_hash(later: Later) -> None:
    seen = later.overhear()
    assert encode_observation(seen)["channel_hash"] == seen.channel_hash
    hear(later.bench, packet_id=9400)
    rows = text("SELECT count(*) FROM observation_history WHERE payload ? 'channel_hash'")
    assert later.bench.scalar(rows) == 1
    assert conversation_id(KEY) == CHANNEL_ID
