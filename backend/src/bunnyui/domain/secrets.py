"""Write-only secret envelopes and their immutable owning context."""

import re
from dataclasses import dataclass, field
from typing import Literal

MAX_SECRET_BYTES = 65_536
MAX_CIPHERTEXT_BYTES = MAX_SECRET_BYTES + 48
_IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}")

type SecretErrorCode = Literal[
    "invalid_binding",
    "invalid_key_id",
    "invalid_public_key",
    "invalid_private_key",
    "invalid_secret",
    "key_unavailable",
    "seal_failed",
    "open_failed",
]


class SecretError(Exception):
    """A stable failure code without secret values or upstream exception text."""

    def __init__(self, code: SecretErrorCode) -> None:
        self.code = code
        super().__init__(code)


def validate_key_id(key_id: str) -> None:
    if type(key_id) is not str or _IDENTIFIER.fullmatch(key_id) is None:
        raise SecretError("invalid_key_id")


@dataclass(frozen=True, slots=True)
class SecretBinding:
    kind: str
    owner_type: str
    owner_id: str

    def __post_init__(self) -> None:
        if any(
            type(value) is not str or _IDENTIFIER.fullmatch(value) is None
            for value in (self.kind, self.owner_type)
        ):
            raise SecretError("invalid_binding")
        if (
            type(self.owner_id) is not str
            or not self.owner_id
            or not self.owner_id.isprintable()
            or self.owner_id != self.owner_id.strip()
        ):
            raise SecretError("invalid_binding")
        try:
            if len(self.owner_id.encode("utf-8")) > 256:
                raise SecretError("invalid_binding")
        except UnicodeEncodeError:
            raise SecretError("invalid_binding") from None


@dataclass(frozen=True, slots=True)
class SealedSecret:
    key_id: str
    ciphertext: bytes = field(repr=False)

    def __post_init__(self) -> None:
        validate_key_id(self.key_id)
        if (
            type(self.ciphertext) is not bytes
            or not 49 <= len(self.ciphertext) <= MAX_CIPHERTEXT_BYTES
        ):
            raise SecretError("invalid_secret")
