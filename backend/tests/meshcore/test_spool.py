"""Pressure hints preserve separate MeshCore receipts and protocol boundaries."""

from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest
from bunnyui.domain.ingestion import IngestionDelivery, TelemetryValue
from bunnyui.domain.observations import utc_now
from bunnyui.runtime.spool import ObservationSpool

from backend.tests.mqtt.test_spool import item


def meshcore(receipt: str) -> IngestionDelivery:
    original = item(receipt)
    return replace(
        original,
        observation=replace(
            original.observation,
            protocol="meshcore",
            native_sender=None,
            native_destination=None,
            gateway_id=None,
            packet_id=0,
            fingerprint_kind="decoded_payload.hmac-sha256.v1:fictional",
            via_mqtt=False,
            connection="tcp",
        ),
    )


def unique(receipt: str, digest: str) -> IngestionDelivery:
    value = meshcore(receipt)
    return replace(value, observation=replace(value.observation, fingerprint=digest * 64))


def local_report(receipt: str, packet_type: str) -> IngestionDelivery:
    """The connected radio's own status or identity, as the adapter reports it."""
    value = unique(receipt, "d")
    telemetry = (TelemetryValue("battery", 3.9, "V"),) if packet_type == "local_status" else ()
    return replace(
        value,
        observation=replace(
            value.observation,
            packet_type=packet_type,
            ingest_class="local_report",
            telemetry=telemetry,
        ),
    )


def filled(tmp_path: Path, *deliveries: IngestionDelivery) -> ObservationSpool:
    """Reopen a spool whose budget holds these records, but not one more."""
    spool = ObservationSpool(tmp_path)
    for delivery in deliveries:
        assert spool.append(delivery)
    # Leave room only for small length differences.
    limit = spool.stats("fictional-source").bytes + 64
    return ObservationSpool(tmp_path, maximum_bytes=limit)


def receipts(spool: ObservationSpool) -> list[str]:
    return [value.receipt_id for value in spool.pending("fictional-source", 2)]


def test_local_status_is_evicted_before_an_older_unique_reception(tmp_path: Path) -> None:
    status = local_report("status", "local_status")
    full = filled(tmp_path, unique("first", "a"), status)
    assert full.append(unique("second", "b"))
    assert receipts(full) == ["first", "second"]
    (gap,) = full.gaps()
    assert (gap["count"], gap["reason"]) == (1, "spool_evicted")
    assert gap["since"] == status.observation.received_at.isoformat()


def test_local_status_is_evicted_before_a_duplicate_copy(tmp_path: Path) -> None:
    status = local_report("status", "local_status")
    full = filled(tmp_path, meshcore("first"), meshcore("copy"), status)
    assert full.append(unique("second", "b"))
    assert receipts(full) == ["first", "copy", "second"]


@pytest.mark.parametrize("digest", ["b", "a"], ids=["unique", "copy"])
def test_full_spool_refuses_local_status_and_counts_the_loss(tmp_path: Path, digest: str) -> None:
    full = filled(tmp_path, unique("first", "a"), unique("second", digest))
    status = local_report("status", "local_status")
    assert not full.append(status)
    assert receipts(full) == ["first", "second"]
    assert full.stats("fictional-source").dropped == 1
    at = status.observation.received_at
    (gap,) = full.gaps()
    assert (gap["source_id"], gap["count"]) == ("fictional-source", 1)
    assert gap["reason"] == "spool_evicted"
    assert (gap["since"], gap["until"]) == (
        at.isoformat(),
        (at + timedelta(microseconds=1)).isoformat(),
    )


def test_local_identity_keeps_the_priority_of_a_unique_record(tmp_path: Path) -> None:
    identity, status = (local_report(kind, kind) for kind in ("local_identity", "local_status"))
    full = filled(tmp_path, identity, status)
    assert full.append(unique("first", "a"))
    assert receipts(full) == ["local_identity", "first"]
    # Among unique records, the oldest is still evicted first.
    assert full.append(unique("second", "b"))
    assert receipts(full) == ["first", "second"]


def test_meshcore_copy_is_evicted_before_older_unique_receptions(tmp_path: Path) -> None:
    spool = ObservationSpool(tmp_path)
    first, other, copy = meshcore("first"), unique("unique", "b"), meshcore("copy")
    for delivery in (first, other, copy):
        assert spool.append(delivery)
    # Every copy is durable until pressure requires a counted eviction.
    assert spool.stats(first.source_id).records == 3
    full = ObservationSpool(tmp_path, maximum_bytes=spool.stats(first.source_id).bytes + 64)
    incoming = meshcore("incoming")
    incoming = replace(incoming, observation=replace(incoming.observation, fingerprint="c" * 64))
    assert full.append(incoming)
    assert [value.receipt_id for value in full.pending(first.source_id, 2)] == [
        "first",
        "unique",
        "incoming",
    ]
    assert full.stats(first.source_id).dropped == 1
    assert sum(gap["count"] for gap in full.gaps()) == 1


@pytest.mark.parametrize("boundary", ["time", "network", "privacy_key", "protocol", "cache"])
def test_unrelated_or_old_content_keeps_unique_pressure_priority(
    tmp_path: Path, boundary: str
) -> None:
    spool = ObservationSpool(tmp_path)
    first, second = meshcore("first"), meshcore("second")
    at = utc_now() - timedelta(minutes=5)
    first = replace(first, observation=replace(first.observation, received_at=at))
    second = replace(second, observation=replace(second.observation, received_at=at))
    if boundary == "time":
        second = replace(
            second, observation=replace(second.observation, received_at=at + timedelta(seconds=121))
        )
    elif boundary == "network":
        second = replace(second, network_id="other-network")
    elif boundary == "privacy_key":
        second = replace(
            second,
            observation=replace(
                second.observation, fingerprint_kind="decoded_payload.hmac-sha256.v1:other"
            ),
        )
    elif boundary == "protocol":
        second = replace(second, observation=replace(second.observation, protocol="meshtastic"))
    else:
        first = replace(first, observation=replace(first.observation, ingest_class="stored"))
    assert spool.append(first) and spool.append(second)
    incoming = meshcore("incoming")
    incoming = replace(incoming, observation=replace(incoming.observation, fingerprint="b" * 64))
    full = ObservationSpool(tmp_path, maximum_bytes=spool.stats(first.source_id).bytes + 64)
    assert full.append(incoming)
    # FIFO wins among unique records. A false duplicate would lose "second" instead.
    assert [value.receipt_id for value in full.pending(first.source_id, 2)] == [
        "second",
        "incoming",
    ]
