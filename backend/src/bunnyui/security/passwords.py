"""Argon2id password hashing using the maintained upstream library."""

from threading import BoundedSemaphore

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# Bound the upstream default 64 MiB operations within the 512 MiB app budget.
_HASH_WORKERS = BoundedSemaphore(2)


class Argon2Passwords:
    def __init__(self) -> None:
        self._hasher = PasswordHasher()

    def hash(self, password: str) -> str:
        with _HASH_WORKERS:
            return self._hasher.hash(password)

    def verify(self, encoded: str, password: str) -> bool:
        try:
            with _HASH_WORKERS:
                return self._hasher.verify(encoded, password)
        except VerificationError, InvalidHashError:
            return False

    def needs_rehash(self, encoded: str) -> bool:
        return self._hasher.check_needs_rehash(encoded)
