"""Functional context binding for submitted-secret retry identities."""

from dataclasses import replace

import pytest
from bunnyui.domain.secrets import MAX_SECRET_BYTES, SecretBinding
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter

KEY = bytes(range(32))
BINDING = SecretBinding("mqtt_credentials", "source", "fictional-source")


def test_secret_retry_identity_is_stable_keyed_and_does_not_expose_input() -> None:
    value = b"fictional submitted credential"
    fingerprinter = HmacSecretFingerprinter(KEY)
    fingerprint = fingerprinter.fingerprint(value, BINDING)
    assert len(fingerprint) == 64 and set(fingerprint) <= set("0123456789abcdef")
    assert fingerprint == HmacSecretFingerprinter(KEY).fingerprint(value, BINDING)
    assert fingerprint != fingerprinter.fingerprint(value + b" changed", BINDING)
    assert fingerprint != HmacSecretFingerprinter(b"z" * 32).fingerprint(value, BINDING)
    assert value.decode() not in repr(fingerprinter)
    assert KEY.hex() not in repr(fingerprinter)
    assert not hasattr(fingerprinter, "open")


@pytest.mark.parametrize(
    "binding",
    [
        replace(BINDING, kind="channel_key"),
        replace(BINDING, owner_type="channel"),
        replace(BINDING, owner_id="another-fictional-source"),
    ],
)
def test_secret_retry_fingerprint_is_bound_to_every_owning_context(binding: SecretBinding) -> None:
    fingerprinter = HmacSecretFingerprinter(KEY)
    value = b"fictional shared bytes"
    assert fingerprinter.fingerprint(value, BINDING) != fingerprinter.fingerprint(value, binding)


@pytest.mark.parametrize("key", [b"", b"x" * 31, b"x" * 33])
def test_fingerprint_key_must_be_exactly_32_bytes(key: bytes) -> None:
    with pytest.raises(ValueError, match=r"^invalid secret fingerprint key$"):
        HmacSecretFingerprinter(key)


@pytest.mark.parametrize("value", [b"", b"x" * (MAX_SECRET_BYTES + 1)])
def test_fingerprint_input_is_bounded(value: bytes) -> None:
    with pytest.raises(ValueError, match=r"^invalid secret fingerprint input$"):
        HmacSecretFingerprinter(KEY).fingerprint(value, BINDING)
