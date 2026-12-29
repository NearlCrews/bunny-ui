"""An endpoint that Meshtastic apps connect to in place of the radio itself.

An endpoint belongs to one direct Meshtastic source. Its port has no sign-in, so these
settings decide only what BunnyUI opens. The host's own configuration decides whether a
network address exists for it.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from bunnyui.domain.sources import SourceError, identifier, node_number

DEFAULT_PORT = 4403
MAX_ENDPOINTS = 8
MAX_SESSIONS = 16
MAX_NAME = 60
ADMINISTRATION_PERIOD = timedelta(hours=1)
# A status older than this describes a session service that stopped or lost its database.
STATUS_LIFETIME = timedelta(seconds=30)


class VirtualNodeError(ValueError):
    """An endpoint value or change is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


@dataclass(frozen=True)
class VirtualNodeSettings:
    name: str
    source_id: str
    port: int = DEFAULT_PORT
    # One remote node that the source's radio reaches over LoRa. None is the radio itself.
    target_node_id: str | None = None
    enabled: bool = False
    # Loopback is always open while the endpoint is enabled. Each network is a choice.
    lan: bool = False
    tailnet: bool = False
    max_sessions: int = 8
    # Without it an app reads the messages and the nodes, and nothing that it sends leaves.
    can_send: bool = True

    def __post_init__(self) -> None:
        name = self.name.strip()
        if not 1 <= len(name) <= MAX_NAME or any(
            ord(char) < 32 or 127 <= ord(char) < 160 for char in name
        ):
            raise VirtualNodeError("invalid_virtual_node_name")
        object.__setattr__(self, "name", name)
        if type(self.port) is not int or not 1024 <= self.port <= 65535:
            raise VirtualNodeError("invalid_virtual_node_port")
        if type(self.max_sessions) is not int or not 1 <= self.max_sessions <= MAX_SESSIONS:
            raise VirtualNodeError("invalid_session_limit")
        if any(
            type(value) is not bool
            for value in (self.enabled, self.lan, self.tailnet, self.can_send)
        ):
            raise VirtualNodeError("invalid_request")
        try:
            identifier(self.source_id)
            if self.target_node_id is not None:
                node_number(self.target_node_id)
                object.__setattr__(self, "target_node_id", self.target_node_id.lower())
        except SourceError as error:
            raise VirtualNodeError(error.code) from error


@dataclass(frozen=True)
class ClientSession:
    """One connected app. The address is deleted with the session, and only for administrators."""

    id: str
    address: str | None
    connected_at: datetime
    # The app has received the whole configuration that it asked for.
    ready: bool


@dataclass(frozen=True)
class RefusedRequest:
    """How often one kind of request was refused. Its content is never kept."""

    kind: str
    count: int
    last_at: datetime


@dataclass(frozen=True)
class VirtualNodeStatus:
    # off, starting, listening, or failed.
    state: str = "off"
    code: str | None = None
    addresses: tuple[str, ...] = ()
    # Whether the radio behind the endpoint is verified at present.
    radio_ready: bool = False
    # When the radio last sent a complete configuration.
    snapshot_at: datetime | None = None
    sessions: tuple[ClientSession, ...] = ()
    refusals: tuple[RefusedRequest, ...] = ()
    observed_at: datetime | None = None


@dataclass(frozen=True)
class VirtualNode:
    id: str
    revision: int
    settings: VirtualNodeSettings
    # Apps can change the radio's settings until this time.
    administration_until: datetime | None = None
    status: VirtualNodeStatus = field(default_factory=VirtualNodeStatus)

    def administration(self, now: datetime) -> bool:
        return (
            self.settings.enabled
            and self.administration_until is not None
            and now < self.administration_until
        )


def current_status(node: VirtualNode, now: datetime) -> VirtualNodeStatus:
    """Return the reported status, or say that no current report exists."""
    status = node.status
    if not node.settings.enabled:
        return VirtualNodeStatus(refusals=status.refusals)
    if status.observed_at is None or now - status.observed_at > STATUS_LIFETIME:
        # Old sessions must not look connected.
        return VirtualNodeStatus(
            state="starting" if status.observed_at is None else "unknown",
            code=None if status.observed_at is None else "session_service_unreported",
            refusals=status.refusals,
        )
    return status
