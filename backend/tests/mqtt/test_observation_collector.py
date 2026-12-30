"""Collector privacy, receipt isolation, and final capture through a real spool."""

import asyncio
import hashlib
import json
import sqlite3
from contextlib import closing, suppress
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from bunnyui.domain.ingestion import (
    BrokerMessage,
    DecodeResult,
    IngestionDelivery,
    MeshObservation,
)
from bunnyui.domain.observation_codec import encode_observation
from bunnyui.domain.observations import IdempotencyConflict, WorkReceipt, utc_now
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import MqttSettings, SourceHealth
from bunnyui.runtime.observation_collector import QUEUE_CAPACITY, ObservationCollector
from bunnyui.runtime.spool import ObservationSpool, SpoolError
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, mqtt_pb2, portnums_pb2
from bunnyui_meshtastic_mqtt import decode

SOURCE = "synthetic-source"
EPOCH = "synthetic-epoch"
KIND = "decoded_payload.hmac-sha256.v1:fictional-v1"
BODY = b"fictional decoded body"


class Admissions:
    """Keep the repository's receipt identity rule without a database."""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, str], dict[str, Any]] = {}
        self.items: list[IngestionDelivery] = []

    def append(self, delivery: IngestionDelivery) -> WorkReceipt:
        key = (delivery.source_id, delivery.receipt_id)
        payload = encode_observation(delivery.observation)
        existing = self.rows.get(key)
        if existing is not None:
            if existing != payload:
                raise IdempotencyConflict("receipt already belongs to another observation")
            return WorkReceipt(delivery.receipt_id, duplicate=True)
        self.rows[key] = payload
        self.items.append(delivery)
        return WorkReceipt(delivery.receipt_id)


class Status:
    def health(self, source: RuntimeSource, health: SourceHealth) -> bool:
        return True

    def submit_gap(self, payload: dict[str, Any]) -> bool:
        return True


def collector(
    directory: Path, admissions: Admissions, *, source: str = SOURCE
) -> ObservationCollector:
    settings = MqttSettings(
        "Synthetic Source",
        "synthetic-network",
        "127.0.0.1",
        ("synthetic/2/e/#",),
        port=9,
        tls=False,
        allow_insecure=True,
        enabled=True,
    )
    return ObservationCollector(
        RuntimeSource(source, 1, 1, "bunny-ui-" + source, settings, None, (), EPOCH),
        ObservationSpool(directory, epoch=EPOCH),
        admissions,
        Status(),
        lambda: True,
        fingerprinter=HmacObservationFingerprinter(bytes(range(32)), "fictional-v1"),
    )


def packet(body: bytes = BODY, packet_id: int = 42) -> mesh_pb2.MeshPacket:
    value = mesh_pb2.MeshPacket(id=packet_id, to=0xFFFFFFFF, hop_start=3, hop_limit=3)
    setattr(value, "from", 0x12345678)
    value.decoded.portnum = portnums_pb2.TEXT_MESSAGE_APP
    value.decoded.payload = body
    return value


def from_mqtt(value: mesh_pb2.MeshPacket) -> DecodeResult:
    envelope = mqtt_pb2.ServiceEnvelope(
        packet=value, channel_id="Synthetic", gateway_id="!aabbccdd"
    )
    return decode(
        BrokerMessage("synthetic/2/e/Synthetic/!aabbccdd", envelope.SerializeToString(), utc_now())
    )


def from_radio(value: mesh_pb2.MeshPacket) -> DecodeResult:
    result = decode_packet(
        value, utc_now(), receiver_id=0x87654321, channel="Synthetic", decoded_by_radio=True
    )
    assert result.observation is not None
    return DecodeResult(replace(result.observation, connection="tcp"))


def observed(result: DecodeResult) -> MeshObservation:
    assert result.observation is not None
    return result.observation


def delivery(receipt: str, packet_id: int, *, at: datetime | None = None) -> IngestionDelivery:
    """Build a record that already crossed the collector's privacy boundary."""
    value = observed(from_mqtt(packet(packet_id=packet_id)))
    protected = HmacObservationFingerprinter(bytes(range(32)), "fictional-v1").protect(
        replace(value, received_at=at or value.received_at)
    )
    return IngestionDelivery(
        SOURCE, 1, 1, "synthetic-network", receipt, protected, restore_epoch=EPOCH
    )


def test_direct_and_mqtt_copies_share_only_a_keyed_identity_on_disk_and_at_admission(
    tmp_path: Path,
) -> None:
    unkeyed = hashlib.sha256(BODY).hexdigest()
    admissions = Admissions()
    mqtt = collector(tmp_path, admissions, source="mqtt-source")
    direct = collector(tmp_path, admissions, source="direct-source")

    async def check() -> None:
        result = from_mqtt(packet())
        assert observed(result).fingerprint == unkeyed
        await mqtt.on_decoded(result, utc_now())
        await direct.on_decoded(from_radio(packet()), utc_now())
        await mqtt.on_decoded(from_mqtt(packet(b"other fictional body")), utc_now())
        # The transient decoder result remains usable by its caller.
        assert observed(result).fingerprint_kind == "decoded_payload"
        await mqtt.capture_once()
        await direct.capture_once()
        stored = mqtt.spool.path.read_bytes()
        assert KIND.encode() in stored
        for absent in (BODY, unkeyed.encode(), bytes.fromhex(unkeyed)):
            assert absent not in stored
        with closing(sqlite3.connect(mqtt.spool.path)) as connection:
            priorities = connection.execute(
                "SELECT source,priority FROM records ORDER BY seq"
            ).fetchall()
        # The cross-transport copy is a duplicate. The changed body is not.
        assert priorities == [("mqtt-source", 2), ("mqtt-source", 2), ("direct-source", 1)]
        await mqtt.replay_once()
        await direct.replay_once()

    asyncio.run(check())
    assert {row["fingerprint_kind"] for row in admissions.rows.values()} == {KIND}
    assert unkeyed not in json.dumps(list(admissions.rows.values()))
    first, changed, copy = (item.observation.fingerprint for item in admissions.items)
    assert first == copy != changed


def test_opaque_ciphertext_keeps_its_existing_identity(tmp_path: Path) -> None:
    value = packet()
    value.encrypted = b"fictional opaque bytes"
    worker = collector(tmp_path, Admissions())
    asyncio.run(worker.on_decoded(from_mqtt(value), utc_now()))
    item = worker.queue.get_nowait().observation
    assert item.decode_state == "encrypted_no_matching_key"
    assert item.fingerprint_kind == "ciphertext" and item.ciphertext == value.encrypted
    assert item.fingerprint == hashlib.sha256(value.encrypted).hexdigest()


def test_replay_waits_for_the_fresh_receipt_and_its_text_after_spool_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admissions = Admissions()
    worker = collector(tmp_path, admissions)
    committed, release = Event(), Event()
    original = worker.spool.append

    def pause_after_commit(item: IngestionDelivery) -> bool:
        stored = original(item)
        committed.set()
        assert release.wait(3)
        return stored

    monkeypatch.setattr(worker.spool, "append", pause_after_commit)

    async def check() -> None:
        result = from_mqtt(packet())
        message = observed(result).message
        assert message is not None
        await worker.on_decoded(result, utc_now())
        capturing = asyncio.create_task(worker.capture_once())
        try:
            assert await asyncio.to_thread(committed.wait, 2)
            await worker.replay_once()
            assert not admissions.items
        finally:
            release.set()
            await capturing
        await worker.replay_once()
        (item,) = admissions.items
        assert not item.delayed and item.observation.message == message

    asyncio.run(check())


def test_legacy_spool_retry_keeps_its_original_identity(tmp_path: Path) -> None:
    admissions = Admissions()
    worker = collector(tmp_path, admissions)
    committed, waiting = (
        replace(
            delivery(receipt, packet_id),
            observation=observed(from_mqtt(packet(packet_id=packet_id))),
        )
        for receipt, packet_id in (("committed", 50), ("waiting", 51))
    )
    # An older process committed the first receipt but exited before its spool
    # acknowledgement. Rewriting either identity here would create a conflict.
    admissions.append(committed)
    assert worker.spool.append(committed) and worker.spool.append(waiting)
    asyncio.run(worker.drain_once())
    assert [item.receipt_id for item in admissions.items] == ["committed", "waiting"]
    assert admissions.items[1].observation.fingerprint_kind == "decoded_payload"
    assert admissions.items[1].observation.fingerprint == waiting.observation.fingerprint
    assert worker.spool.stats(SOURCE).records == 0
    assert worker.spool.stats(SOURCE).dropped == 0 and worker.spool.gaps() == ()


def test_conflicting_delayed_receipt_is_counted_once_without_blocking_later_records(
    tmp_path: Path,
) -> None:
    admissions = Admissions()
    worker = collector(tmp_path, admissions)
    committed = delivery("conflict", 50)
    changed_at = utc_now() - timedelta(hours=1)
    changed = delivery("conflict", 51, at=changed_at)
    admissions.append(committed)
    assert worker.spool.append(changed)

    async def check() -> None:
        await worker.on_decoded(from_mqtt(packet(packet_id=52)), utc_now())
        await worker.drain_once()
        (gap,) = worker.spool.gaps()
        await worker.drain_once()
        assert worker.spool.gaps() == (gap,)

    asyncio.run(check())
    assert admissions.rows[(SOURCE, "conflict")] == encode_observation(committed.observation)
    assert [item.observation.packet_id for item in admissions.items] == [50, 52]
    assert not admissions.items[1].delayed
    stats = worker.spool.stats(SOURCE)
    assert (stats.records, stats.bytes, stats.dropped) == (0, 0, 1)
    (gap,) = worker.spool.gaps()
    assert gap["reason"] == "receipt_conflict" and gap["count"] == 1
    assert gap["source_id"] == SOURCE and gap["restore_epoch"] == EPOCH
    assert gap["since"] == changed_at.isoformat()
    assert gap["until"] == (changed_at + timedelta(microseconds=1)).isoformat()


def test_fresh_receipt_conflict_stays_visible_and_is_only_isolated_after_restart(
    tmp_path: Path,
) -> None:
    admissions = Admissions()
    worker = collector(tmp_path, admissions)
    fresh = delivery("reused", 50)
    admissions.append(delivery("reused", 99))
    worker.queue.put_nowait(fresh)
    with pytest.raises(IdempotencyConflict):
        asyncio.run(worker.drain_once())
    assert worker.spool.stats(SOURCE).records == 1 and worker.spool.gaps() == ()

    restarted = collector(tmp_path, admissions)
    asyncio.run(restarted.drain_once())
    assert restarted.spool.stats(SOURCE).records == 0
    (gap,) = restarted.spool.gaps()
    assert gap["reason"] == "receipt_conflict" and gap["count"] == 1
    assert [item.observation.packet_id for item in admissions.items] == [99]


@pytest.mark.parametrize("available", [QUEUE_CAPACITY + 1, 100, 0])
def test_final_capture_saves_or_counts_the_pending_head_and_full_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, available: int
) -> None:
    total = QUEUE_CAPACITY + 1
    worker = collector(tmp_path, Admissions())
    worker.pending_spool = delivery("pending", 1)
    for index in range(QUEUE_CAPACITY):
        worker.queue.put_nowait(delivery(f"queued-{index}", index + 2))
    append = worker.spool.append
    receiving, saved = False, 0

    def limited(item: IngestionDelivery) -> bool:
        nonlocal saved
        assert not receiving, "the receiver must stop before the final capture"
        if saved == available:
            raise SpoolError
        saved += 1
        return append(item)

    async def receive() -> None:
        nonlocal receiving
        receiving = True
        try:
            await asyncio.Event().wait()
        finally:
            receiving = False

    async def check() -> None:
        stop = asyncio.Event()
        stop.set()
        await asyncio.wait_for(worker.run_session(stop, lambda: None, receive), 60)

    monkeypatch.setattr(worker.spool, "append", limited)
    asyncio.run(check())
    lost = total - available
    assert worker.spool.stats(SOURCE).records == saved == available
    assert worker.pending_spool is None and worker.queue.empty()
    assert worker.local_dropped == lost and worker.losses == {}
    gaps = worker.spool.gaps()
    assert sum(gap["count"] for gap in gaps) == lost
    assert all(gap["reason"] == "spool_unavailable" for gap in gaps)


def test_one_capture_pass_stays_bounded_while_a_receiver_refills_the_queue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    worker = collector(tmp_path, Admissions())
    item = delivery("repeated", 1)
    attempts = 0

    def accepted(_item: IngestionDelivery) -> bool:
        nonlocal attempts
        attempts += 1
        return True

    async def refill() -> None:
        while True:
            while not worker.queue.full():
                worker.queue.put_nowait(item)
            await asyncio.sleep(0)

    async def check() -> None:
        worker.pending_spool = item
        for _ in range(QUEUE_CAPACITY):
            worker.queue.put_nowait(item)
        producer = asyncio.create_task(refill())
        try:
            await asyncio.wait_for(worker.capture_once(), 30)
        finally:
            producer.cancel()
            with suppress(asyncio.CancelledError):
                await producer
        assert not worker.queue.empty()

    monkeypatch.setattr(worker.spool, "append", accepted)
    asyncio.run(check())
    assert attempts == QUEUE_CAPACITY + 1


def test_text_survives_a_database_outage_in_memory_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admissions = Admissions()
    worker = collector(tmp_path, admissions)
    available = False
    monkeypatch.setattr(worker, "admission_allowed", lambda: available)

    async def receive(packet_id: int) -> None:
        await worker.on_decoded(from_mqtt(packet(packet_id=packet_id)), utc_now())
        await worker.drain_once()

    asyncio.run(receive(42))
    assert admissions.items == [] and len(worker.texts) == 1
    assert BODY not in worker.spool.path.read_bytes() and BODY.decode() not in repr(worker.texts)
    available = True
    asyncio.run(receive(43))
    delayed, live = admissions.items
    assert (delayed.delayed, live.delayed) == (True, False)
    for item in (delayed, live):
        assert item.observation.message is not None
        assert item.observation.message.text == BODY.decode()
    assert not worker.texts

    # Another process has the record, but never had its text.
    available = False
    asyncio.run(receive(44))
    later = collector(tmp_path, admissions)
    asyncio.run(later.replay_once())
    assert admissions.items[-1].observation.packet_id == 44
    assert admissions.items[-1].observation.message is None


def test_the_memory_for_text_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    worker = collector(tmp_path, Admissions())
    monkeypatch.setattr(worker, "admission_allowed", lambda: False)
    monkeypatch.setattr("bunnyui.runtime.observation_collector.TEXT_CAPACITY", 2)

    async def receive() -> None:
        for packet_id in range(50, 55):
            await worker.on_decoded(from_mqtt(packet(packet_id=packet_id)), utc_now())
        await worker.capture_once()

    asyncio.run(receive())
    assert len(worker.texts) == 2
    monkeypatch.setattr("bunnyui.runtime.observation_collector.TEXT_SECONDS", -1)
    (item, *_) = worker.spool.pending(SOURCE, 1)
    assert worker._with_text(item) is item  # pyright: ignore[reportPrivateUsage]
