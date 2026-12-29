"""Shared keyed identities for decoded payloads, without transport or storage."""

import hashlib
import hmac
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from bunnyui.domain.ingestion import MeshObservation
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter

KEY = bytes(range(32))
BODY = b"fictional decoded body"


def observation(body: bytes = BODY) -> MeshObservation:
    return MeshObservation(
        received_at=datetime(2026, 12, 23, 12, tzinfo=UTC),
        native_sender=0x12345678,
        native_destination=0xFFFFFFFF,
        packet_id=42,
        gateway_id=0xAABBCCDD,
        channel="Synthetic",
        packet_type="text_message",
        port=1,
        decode_state="decoded_by_gateway",
        authenticity="broker_reported",
        ingest_class="live",
        via_mqtt=False,
        hop_start=3,
        hop_limit=3,
        rssi_dbm=None,
        snr_db=0.0,
        fingerprint=hashlib.sha256(body).hexdigest(),
        fingerprint_kind="decoded_payload",
    )


def test_persisted_format_is_versioned_domain_separated_and_names_its_key() -> None:
    original = observation()
    protected = HmacObservationFingerprinter(KEY, "fictional-v1").protect(original)
    # Changing these bytes without a new version would split saved identities.
    context = b'["bunnyui.observation.decoded_payload",1,"fictional-v1"]'
    message = len(context).to_bytes(4, "big") + context + hashlib.sha256(BODY).digest()
    assert protected.fingerprint == hmac.new(KEY, message, "sha256").hexdigest()
    assert protected.fingerprint_kind == "decoded_payload.hmac-sha256.v1:fictional-v1"
    assert original.fingerprint == hashlib.sha256(BODY).hexdigest()
    assert original.fingerprint_kind == "decoded_payload"
    assert (
        replace(
            protected,
            fingerprint=original.fingerprint,
            fingerprint_kind=original.fingerprint_kind,
        )
        == original
    )


def test_shared_key_matches_equal_payloads_and_separates_different_ones() -> None:
    mqtt = HmacObservationFingerprinter(KEY, "fictional-v1")
    direct = HmacObservationFingerprinter(KEY, "fictional-v1")
    copy = replace(
        observation(),
        connection="tcp",
        gateway_id=0x87654321,
        decode_state="decoded_by_radio",
        channel=None,
    )
    first, second = mqtt.protect(observation()), direct.protect(copy)
    assert (first.fingerprint_kind, first.fingerprint) == (
        second.fingerprint_kind,
        second.fingerprint,
    )
    changed = direct.protect(observation(BODY + b" changed"))
    assert changed.fingerprint_kind == first.fingerprint_kind
    assert changed.fingerprint != first.fingerprint


def test_another_key_or_key_id_never_reuses_an_identity() -> None:
    first = HmacObservationFingerprinter(KEY, "fictional-v1").protect(observation())
    rotated = HmacObservationFingerprinter(b"z" * 32, "fictional-v2").protect(observation())
    relabeled = HmacObservationFingerprinter(KEY, "fictional-v2").protect(observation())
    assert len({first.fingerprint, rotated.fingerprint, relabeled.fingerprint}) == 3
    # Unequal kinds are incomparable, so rotation cannot look like a collision.
    assert first.fingerprint_kind != rotated.fingerprint_kind


def test_opaque_ciphertext_identity_is_returned_unchanged() -> None:
    opaque = replace(
        observation(),
        decode_state="encrypted_no_matching_key",
        port=None,
        fingerprint_kind="ciphertext",
        ciphertext=BODY,
    )
    assert HmacObservationFingerprinter(KEY, "fictional-v1").protect(opaque) is opaque


@pytest.mark.parametrize(
    ("kind", "fingerprint"),
    [
        ("decoded_payload", "a" * 63),
        ("decoded_payload", "A" * 64),
        ("decoded_payload", BODY.decode()),
        ("unreviewed_plugin_kind", "a" * 64),
        ("decoded_payload.hmac-sha256.v1:fictional-v1", "a" * 64),
    ],
)
def test_unclassified_or_malformed_identities_fail_closed(kind: str, fingerprint: str) -> None:
    value = replace(observation(), fingerprint_kind=kind, fingerprint=fingerprint)
    with pytest.raises(ValueError, match=r"^unsupported observation fingerprint$"):
        HmacObservationFingerprinter(KEY, "fictional-v1").protect(value)


@pytest.mark.parametrize("key", [b"", b"x" * 31, b"x" * 33])
def test_key_must_be_exactly_32_bytes(key: bytes) -> None:
    with pytest.raises(ValueError, match=r"^invalid observation fingerprint key$"):
        HmacObservationFingerprinter(key, "fictional-v1")


@pytest.mark.parametrize("key_id", ["", "Upper", "has:colon", "has space", "-edge", "x" * 65])
def test_key_id_is_explicit_and_bounded(key_id: str) -> None:
    with pytest.raises(ValueError, match=r"^invalid observation fingerprint key ID$"):
        HmacObservationFingerprinter(KEY, key_id)


def test_key_is_absent_from_the_default_representation() -> None:
    value = repr(HmacObservationFingerprinter(KEY, "fictional-v1"))
    assert KEY.hex() not in value and repr(KEY) not in value
