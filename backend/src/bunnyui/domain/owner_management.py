"""Local Meshtastic settings operations, their access boundary, and safe receipts."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

# Each setting has its own tested radios and its own approval.
RadioSetting = Literal["name", "display"]
OwnerAction = Literal["read", "rename", "display_read", "display_change"]
OwnerStage = Literal["reading", "writing", "checking", "restarting"]
OwnerEnd = Literal["verified", "rejected", "unknown"]
OwnerState = Literal[
    "queued",
    "reading",
    "writing",
    "checking",
    "restarting",
    "verified",
    "rejected",
    "unknown",
    "canceled",
]
OWNER_PERMISSIONS = ("admin", "radio:command")
SETTING_ACTIONS: dict[RadioSetting, tuple[OwnerAction, OwnerAction]] = {
    "name": ("read", "rename"),
    "display": ("display_read", "display_change"),
}
OWNER_OPERATIONS = tuple(
    f"owner_{action}" for actions in SETTING_ACTIONS.values() for action in actions
)
OWNER_CHANGES = tuple(f"owner_{change}" for _, change in SETTING_ACTIONS.values())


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
class DisplayQualification:
    """A tested combination with a display, and how long that build keeps it on for a zero."""

    radio: OwnerQualification
    default_seconds: int


# A changed timeout restarts the radio. No combination has passed its hardware run yet.
QUALIFIED_DISPLAY_RADIOS: frozenset[DisplayQualification] = frozenset()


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
class DisplaySnapshot:
    seconds: int
    revision: str
    read_at: datetime


@dataclass(frozen=True)
class OwnerManagement:
    target_id: str
    source_id: str | None
    source_name: str | None
    available: bool
    reason: str | None
    snapshot: OwnerSnapshot | None
    last_operation_id: str | None
    display_offered: bool = False


@dataclass(frozen=True)
class DisplayManagement:
    target_id: str
    source_id: str | None
    source_name: str | None
    available: bool
    reason: str | None
    snapshot: DisplaySnapshot | None
    last_operation_id: str | None
    default_seconds: int | None


@dataclass(frozen=True)
class OwnerPreview:
    target_id: str
    source_id: str
    revision: str
    before: str
    after: str


@dataclass(frozen=True)
class DisplayPreview:
    target_id: str
    source_id: str
    revision: str
    before: int
    after: int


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
    display: DisplaySnapshot | None = None


@dataclass(frozen=True)
class OwnerJob:
    id: str
    action: OwnerAction
    enrollment_revision: str
    expected_revision: str | None
    long_name: str | None
    seconds: int | None = None
    # The digest of the complete section that a restarted radio should report.
    expected_section: str | None = None
