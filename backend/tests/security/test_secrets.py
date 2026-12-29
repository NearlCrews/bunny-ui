"""Functional secret storage boundaries using ephemeral, fictional test keys."""

from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

import pytest
from bunnyui.domain.secrets import (
    MAX_CIPHERTEXT_BYTES,
    MAX_SECRET_BYTES,
    SealedSecret,
    SecretBinding,
    SecretError,
)
from bunnyui.ports.secrets import SecretOpener, SecretSealer
from bunnyui.security.secrets import (
    HpkeSecretOpener,
    HpkeSecretSealer,
    MappingPrivateKeys,
    generate_key_pair,
)

_BINDING = SecretBinding("broker.password", "source", "fictional-source")


def _adapters() -> tuple[SecretSealer, SecretOpener]:
    public, private = generate_key_pair()
    return HpkeSecretSealer("master-1", public), HpkeSecretOpener(
        MappingPrivateKeys({"master-1": private})
    )


@pytest.mark.parametrize(
    "value", [b"fictional-password", b"\x00\xff" * 16, b"x" * MAX_SECRET_BYTES]
)
def test_raw_key_pair_and_secret_roundtrip(value: bytes) -> None:
    public, private = generate_key_pair()
    assert len(public) == len(private) == 32
    sealed = HpkeSecretSealer("master-1", public).seal(value, _BINDING)
    assert (
        HpkeSecretOpener(MappingPrivateKeys({"master-1": private})).open(sealed, _BINDING) == value
    )


def test_sealing_randomizes_each_envelope() -> None:
    sealer, opener = _adapters()
    first = sealer.seal(b"fictional-password", _BINDING)
    second = sealer.seal(b"fictional-password", _BINDING)
    assert first.ciphertext != second.ciphertext
    assert opener.open(first, _BINDING) == opener.open(second, _BINDING)


@pytest.mark.parametrize(
    "binding",
    [
        replace(_BINDING, kind="channel.key"),
        replace(_BINDING, owner_type="network"),
        replace(_BINDING, owner_id="other-fictional-source"),
    ],
)
def test_row_context_cannot_be_swapped(binding: SecretBinding) -> None:
    sealer, opener = _adapters()
    sealed = sealer.seal(b"fictional-password", _BINDING)
    with pytest.raises(SecretError, match=r"^open_failed$"):
        opener.open(sealed, binding)


def test_binding_serialization_distinguishes_field_boundaries() -> None:
    sealer, opener = _adapters()
    binding = SecretBinding("a.b", "c", "d")
    sealed = sealer.seal(b"fictional-password", binding)
    with pytest.raises(SecretError, match=r"^open_failed$"):
        opener.open(sealed, SecretBinding("a", "b.c", "d"))


def test_modified_ciphertext_is_rejected_with_a_sanitized_error() -> None:
    sealer, opener = _adapters()
    sealed = sealer.seal(b"fictional-password", _BINDING)
    modified = replace(
        sealed, ciphertext=sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1])
    )
    with pytest.raises(SecretError) as failure:
        opener.open(modified, _BINDING)
    assert failure.value.code == "open_failed"
    assert str(failure.value) == "open_failed"
    assert repr(failure.value) == "SecretError('open_failed')"
    assert failure.value.__suppress_context__


def test_key_id_is_bound_even_when_both_ids_resolve_to_the_same_key() -> None:
    public, private = generate_key_pair()
    sealed = HpkeSecretSealer("master-1", public).seal(b"fictional-password", _BINDING)
    opener = HpkeSecretOpener(MappingPrivateKeys({"master-1": private, "master-2": private}))
    with pytest.raises(SecretError, match=r"^open_failed$"):
        opener.open(replace(sealed, key_id="master-2"), _BINDING)
    with pytest.raises(SecretError, match=r"^key_unavailable$"):
        opener.open(replace(sealed, key_id="missing-key"), _BINDING)


def test_wrong_private_key_is_rejected() -> None:
    public, _ = generate_key_pair()
    _, wrong_private = generate_key_pair()
    sealed = HpkeSecretSealer("master-1", public).seal(b"fictional-password", _BINDING)
    opener = HpkeSecretOpener(MappingPrivateKeys({"master-1": wrong_private}))
    with pytest.raises(SecretError, match=r"^open_failed$"):
        opener.open(sealed, _BINDING)


def test_rotation_reads_old_and_new_keys_until_old_key_is_removed() -> None:
    public_old, private_old = generate_key_pair()
    public_new, private_new = generate_key_pair()
    old = HpkeSecretSealer("master-old", public_old).seal(b"fictional-old", _BINDING)
    new = HpkeSecretSealer("master-new", public_new).seal(b"fictional-new", _BINDING)
    supplied = {"master-old": private_old, "master-new": private_new}
    lookup = MappingPrivateKeys(supplied)
    supplied.clear()
    opener = HpkeSecretOpener(lookup)
    assert opener.open(old, _BINDING) == b"fictional-old"
    assert opener.open(new, _BINDING) == b"fictional-new"
    rotated = HpkeSecretOpener(MappingPrivateKeys({"master-new": private_new}))
    assert rotated.open(new, _BINDING) == b"fictional-new"
    with pytest.raises(SecretError, match=r"^key_unavailable$"):
        rotated.open(old, _BINDING)


def test_public_sealer_has_no_opening_capability_or_private_file_access() -> None:
    public, _ = generate_key_pair()
    with patch("builtins.open", side_effect=AssertionError("No secret file may be read")):
        sealer = HpkeSecretSealer("master-1", public)
        sealed = sealer.seal(b"fictional-password", _BINDING)
    for attribute in ("open", "private_key", "_keys", "_private_key", "__dict__"):
        assert not hasattr(sealer, attribute)
    assert repr(sealed) == "SealedSecret(key_id='master-1')"
    assert "fictional-password" not in repr(sealed)
    assert repr(sealed.ciphertext) not in repr(sealed)


def test_binding_and_envelope_are_immutable() -> None:
    sealer, _ = _adapters()
    sealed = sealer.seal(b"fictional-password", _BINDING)
    for target, attribute in [(_BINDING, "owner_id"), (sealed, "key_id")]:
        with pytest.raises(FrozenInstanceError):
            setattr(target, attribute, "different-value")


@pytest.mark.parametrize("value", [b"", b"x" * (MAX_SECRET_BYTES + 1)])
def test_plaintext_bounds(value: bytes) -> None:
    sealer, _ = _adapters()
    with pytest.raises(SecretError, match=r"^invalid_secret$"):
        sealer.seal(value, _BINDING)


@pytest.mark.parametrize("size", [0, 48, MAX_CIPHERTEXT_BYTES + 1])
def test_ciphertext_bounds(size: int) -> None:
    with pytest.raises(SecretError, match=r"^invalid_secret$"):
        SealedSecret("master-1", b"x" * size)


@pytest.mark.parametrize("value", ["", "a" * 65, "key/name", "key\nname"])
def test_key_id_bounds(value: str) -> None:
    public, _ = generate_key_pair()
    with pytest.raises(SecretError, match=r"^invalid_key_id$"):
        HpkeSecretSealer(value, public)


@pytest.mark.parametrize("size", [0, 31, 33])
def test_invalid_key_material_is_sanitized(size: int) -> None:
    with pytest.raises(SecretError, match=r"^invalid_public_key$"):
        HpkeSecretSealer("master-1", b"x" * size)
    with pytest.raises(SecretError, match=r"^invalid_private_key$"):
        MappingPrivateKeys({"master-1": b"x" * size})


@pytest.mark.parametrize("value", ["", "a" * 257, "é" * 129, " leading", "line\nbreak", "\ud800"])
def test_owner_id_bounds(value: str) -> None:
    with pytest.raises(SecretError, match=r"^invalid_binding$"):
        SecretBinding("broker.password", "source", value)


@pytest.mark.parametrize("value", ["", "a" * 65, "kind/name", "kind\nname"])
def test_binding_identifier_bounds(value: str) -> None:
    with pytest.raises(SecretError, match=r"^invalid_binding$"):
        SecretBinding(value, "source", "fictional-source")
    with pytest.raises(SecretError, match=r"^invalid_binding$"):
        SecretBinding("broker.password", value, "fictional-source")


def test_external_key_lookup_failure_never_exposes_provider_details() -> None:
    class UnavailableKeys:
        def private_key(self, key_id: str) -> bytes | None:
            raise OSError("fictional-private-file-path-and-contents")

    sealer, _ = _adapters()
    sealed = sealer.seal(b"fictional-password", _BINDING)
    with pytest.raises(SecretError) as failure:
        HpkeSecretOpener(UnavailableKeys()).open(sealed, _BINDING)
    assert str(failure.value) == "key_unavailable"
    assert failure.value.__suppress_context__
