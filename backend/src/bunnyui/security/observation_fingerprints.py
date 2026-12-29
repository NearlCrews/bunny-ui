"""Keyed decoded-payload identities for the durable collection boundary."""

import hmac
import json
import re
from dataclasses import replace

from bunnyui.domain.ingestion import MeshObservation

CIPHERTEXT_KIND = "ciphertext"
DECODED_PAYLOAD_KIND = "decoded_payload"
_DIGEST = re.compile(r"[0-9a-f]{64}")
_KEY_ID = re.compile(r"[a-z0-9](?:[a-z0-9._-]{0,62}[a-z0-9])?")


class HmacObservationFingerprinter:
    """Replace transient decoded digests using one key shared by every connector.

    Transport and source are deliberately absent from the context, so copies of
    one payload stay comparable across direct and MQTT collection. The key ID is
    part of the kind, so values made with different keys are never compared.
    """

    __slots__ = ("_context", "_key", "kind")

    def __init__(self, key: bytes, key_id: str) -> None:
        if type(key) is not bytes or len(key) != 32:
            raise ValueError("invalid observation fingerprint key")
        if not _KEY_ID.fullmatch(key_id):
            raise ValueError("invalid observation fingerprint key ID")
        context = json.dumps(
            ["bunnyui.observation.decoded_payload", 1, key_id],
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode("ascii")
        self._key = key
        self._context = len(context).to_bytes(4, "big") + context
        self.kind = f"{DECODED_PAYLOAD_KIND}.hmac-sha256.v1:{key_id}"

    def protect(self, observation: MeshObservation) -> MeshObservation:
        """Return a storable copy, rejecting any identity this boundary cannot classify."""
        if observation.fingerprint_kind == CIPHERTEXT_KIND:
            return observation
        if observation.fingerprint_kind != DECODED_PAYLOAD_KIND or not _DIGEST.fullmatch(
            observation.fingerprint
        ):
            raise ValueError("unsupported observation fingerprint")
        message = self._context + bytes.fromhex(observation.fingerprint)
        return replace(
            observation,
            fingerprint=hmac.digest(self._key, message, "sha256").hex(),
            fingerprint_kind=self.kind,
        )
