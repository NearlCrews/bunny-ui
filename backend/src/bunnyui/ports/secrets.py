"""Separate application sealing and connector opening capabilities."""

from typing import Protocol

from bunnyui.domain.secrets import SealedSecret, SecretBinding


class SecretSealer(Protocol):
    def seal(self, value: bytes, binding: SecretBinding) -> SealedSecret: ...


class SecretFingerprinter(Protocol):
    def fingerprint(self, value: bytes, binding: SecretBinding) -> str: ...


class SecretOpener(Protocol):
    def open(self, secret: SealedSecret, binding: SecretBinding) -> bytes: ...


class PrivateKeyLookup(Protocol):
    """Resolve an explicitly identified key, including retained rotation keys."""

    def private_key(self, key_id: str) -> bytes | None: ...
