"""What one exchange with a radio about one setting reports, whatever its protocol."""

import re
from dataclasses import dataclass
from typing import Literal, Protocol

type ExchangeState = Literal["read", "verified", "mismatch", "rejected", "unknown", "restarting"]


@dataclass(frozen=True)
class ExchangeResult:
    state: ExchangeState
    value: str | int | None = None
    revision: str | None = None
    code: str | None = None
    # The digest of the settings that a restarted radio should report.
    section: str | None = None


class SettingExchange[Frame](Protocol):
    """A connector owns the link and authorizes every write that an exchange returns."""

    write_started: bool
    result: ExchangeResult | None

    def start(self) -> bytes: ...
    def receive(self, frame: Frame, /) -> tuple[bytes, ...]: ...


def require_revision(value: str | None) -> None:
    if value is None or re.fullmatch("[0-9a-f]{64}", value) is None:
        raise ValueError("invalid_owner_revision")
