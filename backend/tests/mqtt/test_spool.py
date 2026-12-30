"""Durable metadata outbox receipts, bounded eviction, and private recovery."""

import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, MeshObservation
from bunnyui.domain.observations import utc_now
from bunnyui.runtime.spool import EVICTION_QUERY, ObservationSpool, SpoolError


def item(receipt: str, *, source: str = "fictional-source") -> IngestionDelivery:
    data = MeshObservation(
        utc_now(),
        0x12345678,
        0xFFFFFFFF,
        42,
        0xAABBCCDD,
        "Synthetic",
        "text_message",
        1,
        "decoded_by_gateway",
        "broker_reported",
        "live",
        True,
        3,
        3,
        None,
        0.0,
        "a" * 64,
        "decoded_payload",
        ciphertext=b"never-store-successfully-decoded-body",
    )
    return IngestionDelivery(source, 2, 2, "original-network", receipt, data)


def test_restart_keeps_receipt_original_network_generation_time_and_delayed_class(
    tmp_path: Path,
) -> None:
    original = item("stable-receipt")
    spool = ObservationSpool(tmp_path)
    assert spool.append(original)
    reopened = ObservationSpool(tmp_path)
    (replay,) = reopened.pending(original.source_id, 9)
    assert replay.receipt_id == original.receipt_id
    assert replay.generation == 9 and replay.origin_generation == 2
    assert replay.network_id == "original-network" and replay.delayed
    assert replay.observation.received_at == original.observation.received_at
    assert replay.observation.snr_db == 0 and replay.observation.rssi_dbm is None
    assert replay.observation.ciphertext is None
    assert b"never-store-successfully-decoded-body" not in spool.path.read_bytes()
    assert spool.path.stat().st_mode & 0o077 == 0
    reopened.acknowledge(original.source_id, original.receipt_id)
    assert reopened.pending(original.source_id, 9) == ()


def test_receipt_retry_is_idempotent_but_conflicting_reuse_is_rejected(tmp_path: Path) -> None:
    spool, original = ObservationSpool(tmp_path), item("same")
    assert spool.append(original) and spool.append(original)
    assert spool.stats(original.source_id).records == 1
    with pytest.raises(SpoolError):
        spool.append(replace(original, network_id="changed-network"))


def test_expired_records_report_loss_and_cannot_reappear(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path)
    old = item("old")
    old = replace(
        old, observation=replace(old.observation, received_at=utc_now() - timedelta(hours=25))
    )
    assert not spool.append(old)
    assert spool.pending(old.source_id, 2) == ()
    assert spool.stats(old.source_id).dropped == 1


def test_shared_budget_evicts_optional_telemetry_before_node_records(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, maximum_bytes=2300)
    telemetry, node = item("telemetry"), item("node", source="second-source")
    telemetry = replace(
        telemetry, observation=replace(telemetry.observation, packet_type="telemetry")
    )
    assert spool.append(telemetry)
    assert spool.append(node)
    assert spool.append(item("new-node"))
    assert spool.stats(telemetry.source_id).dropped >= 1
    assert spool.pending(node.source_id, 2)[0].receipt_id == "node"
    assert (
        sum(spool.stats(source).bytes for source in (telemetry.source_id, node.source_id)) <= 2300
    )


def test_optional_arrival_cannot_evict_higher_priority_receipt(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, maximum_bytes=1500)
    assert spool.append(item("node"))
    optional = item("telemetry")
    optional = replace(optional, observation=replace(optional.observation, packet_type="telemetry"))
    assert not spool.append(optional)
    assert spool.pending(optional.source_id, 2)[0].receipt_id == "node"


def eviction_plan(path: Path) -> list[str]:
    with closing(sqlite3.connect(path)) as connection:
        return [
            str(row[3]) for row in connection.execute("EXPLAIN QUERY PLAN " + EVICTION_QUERY, (2,))
        ]


def test_rejected_optional_receipt_preserves_existing_optional_receipts(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path)
    node = item("node")
    optional = replace(item("old"), observation=replace(node.observation, packet_type="telemetry"))
    assert spool.append(node) and spool.append(optional)
    before = spool.stats(node.source_id)
    full = ObservationSpool(tmp_path, maximum_bytes=before.bytes)

    assert not full.append(replace(optional, receipt_id="new-but-larger"))
    assert full.stats(node.source_id) == replace(before, dropped=1)
    assert [record.receipt_id for record in full.pending(node.source_id, 2)] == ["node", "old"]
    assert [gap["count"] for gap in full.gaps()] == [1]


def test_eviction_uses_its_index_after_upgrading_an_existing_spool(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path)
    for index in range(8):
        assert spool.append(item(f"record-{index}"))
    with closing(sqlite3.connect(spool.path)) as connection, connection:
        connection.execute("DROP INDEX spool_eviction")
    # The earlier schema proves these checks can detect the scan and sort.
    earlier = eviction_plan(spool.path)
    assert any(step.startswith("SCAN") for step in earlier)
    assert any("TEMP B-TREE" in step for step in earlier)

    ObservationSpool(tmp_path)
    upgraded = eviction_plan(spool.path)
    assert upgraded and all("spool_eviction" in step for step in upgraded)
    assert not any(step.startswith("SCAN") or "TEMP B-TREE" in step for step in upgraded)
    assert spool.stats("fictional-source").records == 8


def test_eviction_order_is_telemetry_then_duplicates_then_oldest(tmp_path: Path) -> None:
    def record(receipt: str, packet_id: int, kind: str = "text_message") -> IngestionDelivery:
        value = item(receipt)
        return replace(
            value, observation=replace(value.observation, packet_id=packet_id, packet_type=kind)
        )

    def receipts(spool: ObservationSpool) -> list[str]:
        return [value.receipt_id for value in spool.pending("fictional-source", 2)]

    spool = ObservationSpool(tmp_path)
    assert spool.append(record("first", 1))
    assert spool.append(record("copy", 1))
    assert spool.append(record("optional", 2, "telemetry"))
    # Leave room for small length differences, but not for a fourth record.
    limit = spool.stats("fictional-source").bytes + 64
    full = ObservationSpool(tmp_path, maximum_bytes=limit)
    assert full.append(record("third", 3))
    assert receipts(full) == ["first", "copy", "third"]
    assert full.append(record("fourth", 4))
    assert receipts(full) == ["first", "third", "fourth"]
    assert full.append(record("fifth", 5))
    assert receipts(full) == ["third", "fourth", "fifth"]
    assert not full.append(record("late", 6, "telemetry"))
    assert receipts(full) == ["third", "fourth", "fifth"]
    assert full.stats("fictional-source").dropped == 4


def test_quarantine_reason_is_validated_and_keeps_stored_provenance(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, epoch="same-epoch")
    at = utc_now() - timedelta(hours=2)
    original = item("conflict", source="conflicting-source")
    original = replace(
        original,
        restore_epoch="same-epoch",
        observation=replace(original.observation, received_at=at),
    )
    other = replace(item("other"), restore_epoch="same-epoch")
    assert spool.append(original) and spool.append(other)
    with pytest.raises(ValueError, match=r"^invalid spool quarantine reason$"):
        spool.quarantine(original, "arbitrary caller text")
    assert spool.stats("conflicting-source").records == 1 and spool.gaps() == ()

    spool.quarantine(original, "receipt_conflict")
    spool.quarantine(original, "receipt_conflict")
    assert spool.stats("conflicting-source").records == 0
    assert spool.stats("fictional-source").records == 1
    (gap,) = spool.gaps()
    assert gap["source_id"] == "conflicting-source" and gap["count"] == 1
    assert gap["reason"] == "receipt_conflict" and gap["since"] == at.isoformat()


def test_quarantine_keeps_the_receipt_when_its_loss_cannot_be_recorded(tmp_path: Path) -> None:
    spool, original = ObservationSpool(tmp_path), item("retained")
    assert spool.append(original)
    before = spool.stats(original.source_id)
    with closing(sqlite3.connect(spool.path)) as connection, connection:
        connection.execute(
            "CREATE TRIGGER refuse_loss BEFORE INSERT ON loss_receipts "
            "BEGIN SELECT RAISE(ABORT, 'fictional failure'); END"
        )
    with pytest.raises(SpoolError):
        spool.quarantine(original, "receipt_conflict")
    assert spool.stats(original.source_id) == before
    with closing(sqlite3.connect(spool.path)) as connection, connection:
        connection.execute("DROP TRIGGER refuse_loss")
    spool.quarantine(original, "receipt_conflict")
    assert spool.stats(original.source_id).records == 0
    assert [gap["count"] for gap in spool.gaps()] == [1]


def test_concurrent_source_admission_stays_within_global_budget(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, maximum_bytes=5000)
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert all(
            pool.map(
                spool.append,
                [item(str(index), source=f"source-{index % 2}") for index in range(20)],
            )
        )
    stats = [spool.stats(f"source-{index}") for index in range(2)]
    assert sum(record.bytes for record in stats) <= 5000
    assert sum(record.records for record in stats) < 20
    assert sum(record.dropped for record in stats) > 0


def test_symlink_or_public_storage_is_rejected(tmp_path: Path) -> None:
    public = tmp_path / "public"
    public.mkdir(mode=0o755)
    public.chmod(0o755)
    with pytest.raises(SpoolError):
        ObservationSpool(public)
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    target = tmp_path / "elsewhere"
    target.write_text("untouched")
    (private / "observations.sqlite3").symlink_to(target)
    with pytest.raises(OSError):
        ObservationSpool(private)
    assert target.read_text() == "untouched"
    os.chmod(target, 0o600)


def test_restore_epoch_quarantines_newer_origin_and_continues_fresh_data(tmp_path: Path) -> None:
    old = replace(
        item("newer-than-backup"), generation=20, origin_generation=20, restore_epoch="old-epoch"
    )
    spool = ObservationSpool(tmp_path, epoch="old-epoch")
    assert spool.append(old)
    restored = ObservationSpool(tmp_path, epoch="restored-epoch")
    fresh = replace(
        item("fresh"), generation=11, origin_generation=11, restore_epoch="restored-epoch"
    )
    assert restored.append(fresh)
    (replay,) = restored.pending(old.source_id, 11)
    assert replay.receipt_id == "fresh"
    (gap,) = restored.gaps()
    assert gap["count"] == 1 and gap["reason"] == "restore_quarantine"
    assert gap["restore_epoch"] == "restored-epoch"
    assert gap["since"] == old.observation.received_at.isoformat()
    assert datetime.fromisoformat(gap["until"]) > old.observation.received_at


def test_loss_receipts_survive_restart_and_do_not_mutate_after_submission(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, maximum_bytes=1500, epoch="same-epoch")
    first = item("first-disabled")
    assert spool.append(first)
    second = item("evicts-disabled", source="active-source")
    second = replace(second, observation=replace(second.observation, packet_id=43))
    assert spool.append(second)
    (first_gap,) = spool.gaps()
    assert first_gap["source_id"] == first.source_id and first_gap["count"] == 1
    reopened = ObservationSpool(tmp_path, maximum_bytes=1500, epoch="same-epoch")
    assert reopened.gaps() == (first_gap,)
    assert reopened.append(item("another-eviction"))
    assert first_gap in reopened.gaps()
    reopened.acknowledge_gap(first_gap["gap_id"])
    assert first_gap not in reopened.gaps()


def test_sqlite_lock_timeout_is_finite_and_does_not_delete_receipt(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path, lock_timeout=0.02)
    original = item("locked")
    with sqlite3.connect(spool.path) as blocker:
        blocker.execute("BEGIN EXCLUSIVE")
        with pytest.raises(SpoolError):
            spool.append(original)
        blocker.rollback()
    assert spool.append(original)
    assert spool.pending(original.source_id, 2)[0].receipt_id == original.receipt_id
