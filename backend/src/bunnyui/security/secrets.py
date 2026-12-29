"""HPKE secret sealing using cryptography's complete RFC 9180 suite API.

Verified against cryptography 51.0.1 on December 23, 2026:
https://cryptography.io/en/51.0.1/hazmat/primitives/hpke/
The application supplies only a public key. File access belongs to composition.
"""

import json
from collections.abc import Mapping
from types import MappingProxyType

from bunnyui.domain.secrets import (
    MAX_SECRET_BYTES,
    SealedSecret,
    SecretBinding,
    SecretError,
    validate_key_id,
)
from bunnyui.ports.secrets import PrivateKeyLookup
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.hpke import AEAD, KDF, KEM, Suite

_SUITE = Suite(KEM.X25519, KDF.HKDF_SHA256, AEAD.AES_128_GCM)


def _info(key_id: str, binding: SecretBinding) -> bytes:
    # Ordered JSON fields prevent ambiguous concatenation across owning rows.
    return json.dumps(
        ["hoptrellis.secret", 1, key_id, binding.kind, binding.owner_type, binding.owner_id],
        ensure_ascii=True,
        separators=(",", ":"),
    ).encode("ascii")


def generate_key_pair() -> tuple[bytes, bytes]:
    """Return (public, private) raw 32-byte keys without file access or logging."""
    private = X25519PrivateKey.generate()
    return private.public_key().public_bytes_raw(), private.private_bytes_raw()


class HpkeSecretSealer:
    """Public-only sealing capability used by the application process."""

    __slots__ = ("_key_id", "_public_key")

    def __init__(self, key_id: str, public_key: bytes) -> None:
        validate_key_id(key_id)
        try:
            if type(public_key) is not bytes:
                raise ValueError
            self._public_key = X25519PublicKey.from_public_bytes(public_key)
        except ValueError, TypeError:
            raise SecretError("invalid_public_key") from None
        self._key_id = key_id

    def seal(self, value: bytes, binding: SecretBinding) -> SealedSecret:
        if type(value) is not bytes or not 1 <= len(value) <= MAX_SECRET_BYTES:
            raise SecretError("invalid_secret")
        try:
            ciphertext = _SUITE.encrypt(value, self._public_key, info=_info(self._key_id, binding))
        except ValueError, TypeError:
            raise SecretError("seal_failed") from None
        return SealedSecret(self._key_id, ciphertext)


class MappingPrivateKeys:
    """An immutable in-memory rotation inventory for connector composition."""

    __slots__ = ("_keys",)

    def __init__(self, keys: Mapping[str, bytes]) -> None:
        copied: dict[str, bytes] = {}
        for key_id, value in keys.items():
            validate_key_id(key_id)
            if type(value) is not bytes or len(value) != 32:
                raise SecretError("invalid_private_key")
            copied[key_id] = value
        self._keys: Mapping[str, bytes] = MappingProxyType(copied)

    def private_key(self, key_id: str) -> bytes | None:
        return self._keys.get(key_id)


class HpkeSecretOpener:
    """Private-key opening capability supplied only to trusted secret users."""

    __slots__ = ("_keys",)

    def __init__(self, keys: PrivateKeyLookup) -> None:
        self._keys = keys

    def open(self, secret: SealedSecret, binding: SecretBinding) -> bytes:
        try:
            raw_key = self._keys.private_key(secret.key_id)
        except OSError, LookupError, ValueError, TypeError:
            raise SecretError("key_unavailable") from None
        if raw_key is None:
            raise SecretError("key_unavailable")
        try:
            if type(raw_key) is not bytes:
                raise ValueError
            private_key = X25519PrivateKey.from_private_bytes(raw_key)
        except ValueError, TypeError:
            raise SecretError("invalid_private_key") from None
        try:
            return _SUITE.decrypt(
                secret.ciphertext, private_key, info=_info(secret.key_id, binding)
            )
        except InvalidTag, ValueError, TypeError:
            raise SecretError("open_failed") from None
