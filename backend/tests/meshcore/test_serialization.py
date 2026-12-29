"""Versioned MeshCore metadata beside the unchanged Meshtastic durable form."""

import json
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.ingestion import (
    IngestionDelivery,
    MeshObservation,
    NeighborReport,
    NodeClaim,
    PositionSample,
    PublicKeyClaim,
    RouteReport,
    TelemetryValue,
)
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
SENDER, DESTINATION, GATEWAY = "a1" * 32, "b2" * 32, "c3" * 32

# The exact form that releases before MeshCore support wrote to receipts and spools.
LEGACY: dict[str, Any] = {
    "received_at": "2026-12-23T12:00:00+00:00",
    "native_sender": 0x12345678,
    "native_destination": 0xFFFFFFFF,
    "packet_id": 42,
    "gateway_id": 0x87654321,
    "channel": "Fictional",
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
        "native_id": 0x12345678,
        "name": "Fictional node",
        "short_name": None,
        "public_key": "61" * 32,
        "firmware": None,
    },
    "position": None,
    "neighbors": None,
    "telemetry": [{"name": "voltage", "value": 3.9, "unit": "V"}],
    "traceroute": None,
    "is_map_report": False,
    "notes": ["mqtt_gateway_claim_unverified"],
    "key_id": None,
    "reported_at": None,
    "payload_bytes": 0,
    "reported_time_state": "absent",
    "connection": "mqtt",
}


def meshtastic(at: datetime = NOW) -> MeshObservation:
    return MeshObservation(
        at,
        0x12345678,
        0xFFFFFFFF,
        42,
        0x87654321,
        "Fictional",
        "nodeinfo",
        4,
        "decoded_by_gateway",
        "broker_reported",
        "live",
        False,
        3,
        3,
        -90.0,
        7.5,
        "a" * 64,
        "decoded_payload",
        node_claim=NodeClaim(0x12345678, "Fictional node", public_key=b"a" * 32),
        telemetry=(TelemetryValue("voltage", 3.9, "V"),),
        notes=("mqtt_gateway_claim_unverified",),
    )


def meshcore(at: datetime = NOW) -> MeshObservation:
    return MeshObservation(
        received_at=at,
        native_sender=None,
        native_destination=None,
        packet_id=0,
        gateway_id=None,
        channel=None,
        packet_type="advert",
        port=4,
        decode_state="decoded_by_radio",
        authenticity="unverified",
        ingest_class="live",
        via_mqtt=False,
        hop_start=0,
        hop_limit=0,
        rssi_dbm=-101.0,
        snr_db=-3.25,
        fingerprint="d" * 64,
        fingerprint_kind="decoded_payload",
        position=PositionSample(10.5, 20.25),
        telemetry=(TelemetryValue("battery", 3.9, "V"),),
        notes=("fictional_note",),
        connection="tcp",
        protocol="meshcore",
        sender_key=SENDER,
        destination_key=DESTINATION,
        gateway_key=GATEWAY,
        # Joined emoji are ordinary in node names and must survive claim cleaning.
        key_claim=PublicKeyClaim(SENDER, "Farm \U0001f468\u200d\U0001f33e", "1.19.0", "client"),
        path_refs=("a1", "0b0c", "0d0e0f"),
        route_type=1,
    )


def test_meshtastic_keeps_its_exact_unversioned_form_in_both_directions() -> None:
    assert encode_observation(meshtastic()) == LEGACY
    assert decode_observation(LEGACY) == meshtastic()
    # Extension values on a Meshtastic record can never reach a durable boundary.
    extended = replace(
        meshtastic(), sender_key=SENDER, path_refs=("a1",), key_claim=PublicKeyClaim(SENDER)
    )
    assert encode_observation(extended) == LEGACY


def test_meshcore_round_trip_keeps_full_keys_paths_and_signal() -> None:
    encoded = encode_observation(meshcore())
    assert encoded["schema_version"] == 2 and encoded["protocol"] == "meshcore"
    assert encoded["path_refs"] == ["a1", "0b0c", "0d0e0f"] and encoded["route_type"] == 1
    assert encoded["key_claim"]["public_key"] == SENDER
    assert decode_observation(json.loads(json.dumps(encoded))) == meshcore()
    missing = replace(meshcore(), rssi_dbm=None, snr_db=None, route_type=None, path_refs=())
    assert decode_observation(encode_observation(missing)) == missing


@pytest.mark.parametrize(
    "change,code",
    [
        ({"schema_version": 1}, "unsupported_observation_version"),
        ({"schema_version": 3}, "unsupported_observation_version"),
        ({"schema_version": None}, "unsupported_observation_version"),
        ({"protocol": "meshtastic"}, "unsupported_observation_protocol"),
        ({"protocol": "fictional"}, "unsupported_observation_protocol"),
        ({"ciphertext": "00ff"}, "invalid_meshcore_observation"),
        ({"packet_id": 7}, "invalid_meshcore_observation"),
        ({"native_sender": 7}, "invalid_meshcore_observation"),
    ],
)
def test_decoder_rejects_unsupported_or_reinterpreted_records(
    change: dict[str, Any], code: str
) -> None:
    with pytest.raises(SourceError, match=code):
        decode_observation(encode_observation(meshcore()) | change)


def test_decoder_rejects_unversioned_extensions_and_encoder_rejects_other_protocols() -> None:
    unversioned = encode_observation(meshcore())
    del unversioned["schema_version"]
    for payload in (unversioned, LEGACY | {"protocol": "meshtastic"}):
        with pytest.raises(SourceError, match="unsupported_observation_version"):
            decode_observation(payload)
    with pytest.raises(SourceError, match="unsupported_observation_protocol"):
        encode_observation(replace(meshcore(), protocol="fictional"))


@pytest.mark.parametrize(
    "changes",
    [
        {"native_sender": 1},
        {"native_destination": 1},
        {"gateway_id": 1},
        {"packet_id": 1},
        {"node_claim": NodeClaim(1)},
        {"neighbors": NeighborReport(1, ())},
        {"traceroute": RouteReport((1,))},
        {"sender_key": SENDER[:12]},
        {"destination_key": DESTINATION.upper()},
        {"gateway_key": ""},
        {"key_claim": PublicKeyClaim("a1")},
        {"path_refs": (SENDER,)},
        {"path_refs": ("a",)},
        {"path_refs": ("a1",) * 185},
        {"route_type": 4},
        {"connection": "mqtt"},
        {"fingerprint_kind": "ciphertext"},
    ],
)
def test_meshcore_never_stores_integer_aliases_or_prefix_identities(
    changes: dict[str, Any],
) -> None:
    with pytest.raises(SourceError, match="invalid_meshcore_observation"):
        encode_observation(replace(meshcore(), **changes))


@pytest.mark.parametrize("port", [None, 2])
def test_opaque_meshcore_frames_keep_no_ciphertext_and_no_derived_claims(port: int | None) -> None:
    opaque = replace(
        meshcore(), decode_state="encrypted_no_matching_key", port=port, ciphertext=b"canary"
    )
    encoded = encode_observation(opaque)
    assert b"canary".hex() not in json.dumps(encoded)
    assert encoded["ciphertext"] is encoded["key_claim"] is encoded["position"] is None
    assert encoded["telemetry"] == []
    # The frame still counts, with its keys, path, and signal.
    assert encoded["sender_key"] == SENDER and encoded["snr_db"] == -3.25


@pytest.mark.parametrize("name", ["", "x" * 121, "nul\x00byte", "line\nbreak", "\ud800"])
def test_hostile_claim_text_is_dropped_without_rejecting_the_observation(name: str) -> None:
    encoded = encode_observation(
        replace(meshcore(), key_claim=PublicKeyClaim(SENDER, name, "1.19.0"))
    )
    assert encoded["key_claim"] == {
        "public_key": SENDER,
        "name": None,
        "firmware": "1.19.0",
        "role": None,
    }


def test_local_status_never_carries_a_reception_signal() -> None:
    encoded = encode_observation(replace(meshcore(), ingest_class="local_report"))
    assert encoded["rssi_dbm"] is encoded["snr_db"] is None


def test_one_spool_replays_legacy_and_meshcore_records_with_protected_digests(
    tmp_path: Path,
) -> None:
    at = utc_now()
    protect = HmacObservationFingerprinter(bytes(range(32)), "fictional").protect
    items = [
        IngestionDelivery("legacy", 1, 1, "network-a", "one", meshtastic(at)),
        IngestionDelivery("companion", 1, 1, "network-b", "two", protect(meshcore(at))),
    ]
    spool = ObservationSpool(tmp_path)
    assert all(spool.append(item) for item in items)
    reopened = ObservationSpool(tmp_path)
    for item in items:
        # An identical retry matches the stored text exactly.
        assert reopened.append(item)
        assert reopened.pending(item.source_id, 2) == (replace(item, generation=2, delayed=True),)
    stored = items[1].observation
    assert stored.fingerprint != "d" * 64
    assert stored.fingerprint_kind == "decoded_payload.hmac-sha256.v1:fictional"
    assert (b"d" * 64) not in spool.path.read_bytes()
