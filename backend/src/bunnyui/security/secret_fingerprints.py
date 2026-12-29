"""Keyed retry identities with a capability separate from secret opening."""

import hmac
import json

from bunnyui.domain.secrets import MAX_SECRET_BYTES, SecretBinding


class HmacSecretFingerprinter:
    """Fingerprint submitted values using an independent application-only key."""

    __slots__ = ("_key",)

    def __init__(self, key: bytes) -> None:
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("invalid secret fingerprint key")
        self._key = key

    def fingerprint(self, value: bytes, binding: SecretBinding) -> str:
        if type(value) is not bytes or not 1 <= len(value) <= MAX_SECRET_BYTES:
            raise ValueError("invalid secret fingerprint input")
        context = json.dumps(
            [
                "hoptrellis.secret.retry",
                1,
                binding.kind,
                binding.owner_type,
                binding.owner_id,
            ],
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")
        message = len(context).to_bytes(4, "big") + context + value
        return hmac.digest(self._key, message, "sha256").hex()
