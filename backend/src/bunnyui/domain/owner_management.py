"""Local Meshtastic owner-name operations, their access boundary, and safe receipts."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

OwnerAction = Literal["read", "rename"]
OwnerStage = Literal["reading", "writing", "checking"]
OwnerEnd = Literal["verified", "rejected", "unknown"]
OwnerState = Literal[
    "queued", "reading", "writing", "checking", "verified", "rejected", "unknown", "canceled"
]
OWNER_PERMISSIONS = ("admin", "radio:command")
OWNER_OPERATIONS = ("owner_read", "owner_rename")


@dataclass(frozen=True)
class OwnerQualification:
    """One tested combination. It names no radio, so it holds for every installation."""

    transport: str
    board: int
    firmware: str
    role: int


# Add a combination only after its hardware acceptance run. The compatibility table in
# docs/plans/node-management/implementation.md records each run.
QUALIFIED_OWNER_RADIOS = frozenset(
    {
        OwnerQualification("serial", 110, "2.8.4.069a8b4", 0),  # Heltec V4, client
    }
)


@dataclass(frozen=True)
class OwnerProfile:
    """One physical radio on one configured source, as an owner's enrollment names it."""

    source_id: str
    network_id: str
    native_id: str
    transport: str
    endpoint: str
    port: int
    board: int
    firmware: str
    role: int

    @property
    def qualification(self) -> OwnerQualification:
        return OwnerQualification(self.transport, self.board, self.firmware, self.role)


@dataclass(frozen=True)
class OwnerEnrollment:
    target_id: str
    source_id: str | None
    source_name: str | None
    qualified: bool
    enrolled: bool
    revision: str
    reason: str | None


@dataclass(frozen=True)
class OwnerSnapshot:
    long_name: str
    revision: str
    read_at: datetime
    rename_blocked_reason: str | None = None


@dataclass(frozen=True)
class OwnerManagement:
    target_id: str
    source_id: str | None
    source_name: str | None
    available: bool
    reason: str | None
    snapshot: OwnerSnapshot | None
    last_operation_id: str | None


@dataclass(frozen=True)
class OwnerPreview:
    target_id: str
    source_id: str
    revision: str
    before: str
    after: str


@dataclass(frozen=True)
class OwnerOperation:
    id: str
    target_id: str
    source_id: str
    action: OwnerAction
    state: OwnerState
    code: str | None
    snapshot: OwnerSnapshot | None
    created_at: datetime
    expires_at: datetime


@dataclass(frozen=True)
class OwnerJob:
    id: str
    action: OwnerAction
    enrollment_revision: str
    expected_revision: str | None
    long_name: str | None
