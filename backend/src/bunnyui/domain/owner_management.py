"""Local radio settings operations, their access boundary, and safe receipts."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

# Each setting has its own tested radios and its own approval.
RadioSetting = Literal["name", "display", "remote", "preset", "restart"]
OwnerAction = Literal[
    "read",
    "rename",
    "display_read",
    "display_change",
    "remote_read",
    "remote_change",
    "preset_read",
    "preset_change",
    "restart_read",
    "restart_change",
]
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
    "remote": ("remote_read", "remote_change"),
    "preset": ("preset_read", "preset_change"),
    "restart": ("restart_read", "restart_change"),
}
# A later connection checks these changes, because the radio restarts after them.
RESTARTING_SETTINGS = frozenset[RadioSetting]({"display", "restart"})
OWNER_OPERATIONS = tuple(
    f"owner_{action}" for actions in SETTING_ACTIONS.values() for action in actions
)
OWNER_CHANGES = tuple(f"owner_{change}" for _, change in SETTING_ACTIONS.values())


@dataclass(frozen=True)
class OwnerQualification:
    """One tested combination. It names no radio, so it holds for every installation.

    Meshtastic reports its board and role as numbers. MeshCore reports them as words.
    A radio that is reached over the mesh has the transport `mesh`.
    """

    transport: str
    board: int | str
    firmware: str
    role: int | str


# The tested combinations of each setting. The number is what a saved zero means on that
# build, for the settings that have such a value.
type TestedRadios = Mapping[RadioSetting, Mapping[OwnerQualification, int | None]]

# Add a combination only after its hardware acceptance run. The compatibility table in
# docs/plans/node-management/implementation.md records each run.
_HELTEC_V4_CLIENT = OwnerQualification("serial", 110, "2.8.4.069a8b4", 0)
TESTED_RADIOS: TestedRadios = {
    "name": {
        _HELTEC_V4_CLIENT: None,
        # BunnyUI only reads the name of a repeater.
        OwnerQualification("serial", "RAK 3401", "v1.19.0-a292187", "repeater"): None,
    },
    "display": {_HELTEC_V4_CLIENT: 600},
    "preset": {_HELTEC_V4_CLIENT: None},
    "restart": {_HELTEC_V4_CLIENT: None},
    # The connected sender, and the radio that it reaches.
    "remote": {
        _HELTEC_V4_CLIENT: None,
        OwnerQualification("mesh", 110, "2.8.4.069a8b4", 0): None,
    },
}


# How long one exchange with a radio over the mesh can take, with every radio on its way.
REMOTE_EXCHANGE_SECONDS = 100


@dataclass(frozen=True)
class RemoteTarget:
    """A radio without a connection of its own, and the key that its replies must match."""

    native_id: str
    public_key: str


def qualified_radios(tested: TestedRadios, transport: str) -> frozenset[OwnerQualification]:
    """Every combination on this kind of connection that has at least one tested setting."""
    return frozenset(
        radio for radios in tested.values() for radio in radios if radio.transport == transport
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
    board: int | str
    firmware: str
    role: int | str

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
    # The reason as a sentence.
    explanation: str | None
    # What this permission lets BunnyUI do beyond the connection, as a sentence.
    note: str | None


@dataclass(frozen=True)
class OwnerSnapshot:
    long_name: str
    revision: str
    read_at: datetime
    rename_blocked_reason: str | None = None


@dataclass(frozen=True)
class SettingReading:
    """What the radio reported for one setting, and the same value in words."""

    value: str | int
    text: str
    revision: str
    read_at: datetime
    # Why this value can only be read, as a sentence.
    blocked: str | None


@dataclass(frozen=True)
class SettingSummary:
    """A setting that BunnyUI tested on this radio, or that its owner has allowed."""

    setting: RadioSetting
    # The saved value in words, or why there is none.
    text: str


@dataclass(frozen=True)
class OwnerManagement:
    target_id: str
    source_id: str | None
    source_name: str | None
    available: bool
    reason: str | None
    snapshot: OwnerSnapshot | None
    last_operation_id: str | None
    settings: tuple[SettingSummary, ...]
    explanation: str | None


@dataclass(frozen=True)
class SettingChoice:
    value: int
    label: str


@dataclass(frozen=True)
class SettingForm:
    """What a screen says about one setting. Without choices it is a text field."""

    label: str
    hint: str
    saved: str
    read: str
    review: str
    effect: str
    apply: str
    choices: tuple[SettingChoice, ...]
    # How to reach the radio again, for a change that can cut off access.
    recovery: str | None
    # What a person has to type before such a change. It names the radio, not the change.
    confirm: str | None


@dataclass(frozen=True)
class SettingManagement:
    target_id: str
    source_id: str | None
    source_name: str | None
    available: bool
    explanation: str | None
    reading: SettingReading | None
    last_operation_id: str | None
    form: SettingForm


@dataclass(frozen=True)
class OwnerPreview:
    target_id: str
    source_id: str
    revision: str
    before: str
    after: str


@dataclass(frozen=True)
class SettingPreview:
    target_id: str
    source_id: str
    revision: str
    before: str | int
    after: str | int
    before_text: str
    after_text: str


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
    setting: RadioSetting
    changes: bool
    explanation: str | None
    reading: SettingReading | None


@dataclass(frozen=True)
class OwnerJob:
    id: str
    action: OwnerAction
    enrollment_revision: str
    expected_revision: str | None
    value: str | int | None
    # The digest of the complete section that a restarted radio should report.
    expected_section: str | None = None
    remote: RemoteTarget | None = None
