"""A name on the tailnet that leads to one virtual node.

A publication is not a promise. Each fact below has its own source and time: what the
administrator wants, what the tailnet reports, whether the port accepts apps, and whether an
app has ever connected through the name.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

PORT = 4403
# One name for each virtual node, and a second one while a name changes.
MAX_PUBLICATIONS = 16
# Tailscale's own limit is one DNS label. Its text also appears in the name of a one-time key.
MAX_LABEL = 40
TAG = "tag:bunnyui"
STATUS_LIFETIME = timedelta(seconds=30)
DRAIN_PERIOD = timedelta(seconds=60)
JOIN_KEY_SECONDS = 300
MAX_ACCESS_KEY = 200
EXPIRY_WARNING = timedelta(days=14)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?")
_ACCESS_KEY = re.compile(r"tskey-api-[A-Za-z0-9]+-[A-Za-z0-9]+")


class PublicationError(ValueError):
    """A publication value or change is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


def publication_label(value: str) -> str:
    label = value.strip().lower()
    if not 1 <= len(label) <= MAX_LABEL or _LABEL.fullmatch(label) is None:
        raise PublicationError("invalid_publication_label")
    return label


def access_key(value: str) -> str:
    """Validate the form of the stored key, and never repeat its value in an error."""
    key = value.strip()
    if len(key) > MAX_ACCESS_KEY or _ACCESS_KEY.fullmatch(key) is None:
        raise PublicationError("invalid_access_key")
    return key


@dataclass(frozen=True)
class Binding:
    """The radio identity behind a name, as the administrator reviewed it."""

    source_id: str
    radio_node_id: str
    target_node_id: str | None = None


@dataclass(frozen=True)
class PublicationStatus:
    """What the publisher and the session service last reported."""

    # off, waiting_for_key, connecting, connected, expired, removed, tag_refused, or unavailable.
    tailnet: str = "off"
    code: str | None = None
    # Only what Tailscale reports, and never a name built from the label.
    full_name: str | None = None
    # Whether the session service accepts apps through this name.
    port_open: bool = False
    sessions: int = 0
    observed_at: datetime | None = None


@dataclass(frozen=True)
class Publication:
    id: str
    revision: int
    virtual_node_id: str
    label: str
    wanted: bool
    binding: Binding
    # The older name that this one takes over from.
    replaces_id: str | None = None
    retiring_since: datetime | None = None
    # The device in Tailscale that BunnyUI added for this name, and no other device.
    device_id: str | None = None
    # When an app last completed its handshake through this name.
    last_app_at: datetime | None = None
    # The virtual node now leads to another radio than the one that was reviewed, or another
    # Tailscale account approved the name of the web page.
    binding_changed: bool = False
    # Set if apps use the name of the web page: the account whose devices can connect, or the
    # one to review after a change.
    web_account: str | None = None
    # The one word for a list, which `publication_state` derives from everything else.
    state: str = "starting"
    status: PublicationStatus = field(default_factory=PublicationStatus)


@dataclass(frozen=True)
class AccessKey:
    """What is known about the stored key. Its value has no path back out."""

    stored: bool = False
    revision: int = 0
    # unchecked, valid, refused, expired, or unreachable.
    state: str = "missing"
    expires_at: datetime | None = None
    checked_at: datetime | None = None


def name_conflict(publication: Publication) -> bool:
    """Tailscale silently adds a number when another device has the name.

    The page shows the whole address of its own name, so a number does no harm there.
    """
    if publication.web_account is not None:
        return False
    name = publication.status.full_name
    return name is not None and name.split(".", 1)[0] != publication.label


def publication_state(publication: Publication, now: datetime) -> str:
    """Reduce the facts to one word, which claims no more than the weakest of them."""
    status = publication.status
    if publication.retiring_since is not None:
        return "retiring"
    if publication.binding_changed:
        return "binding_changed"
    if not publication.wanted:
        return "off"
    if status.observed_at is None:
        return "starting"
    if now - status.observed_at > STATUS_LIFETIME:
        return "unknown"
    if status.tailnet != "connected":
        return status.tailnet
    if name_conflict(publication):
        return "name_conflict"
    if status.full_name is None or not status.port_open:
        return "port_closed"
    return "published"
