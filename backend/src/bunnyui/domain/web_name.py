"""The name of the web page in a private Tailscale network.

A person adds it through a sign-in page of Tailscale, so that the device belongs to that
person. BunnyUI starts such a sign-in only after a press, and never because a row exists.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.publications import EXPIRY_WARNING, STATUS_LIFETIME

DEFAULT_LABEL = "bunnyui"
# A link that nobody uses ends after this time, although Tailscale would accept it longer.
SIGN_IN_PERIOD = timedelta(minutes=30)
MACHINES = "https://console.tailscale.com/admin/machines"
DNS = "https://console.tailscale.com/admin/dns"
# Only Tailscale's own page may appear behind the button, whatever the publisher says.
_LINK = re.compile(r"https://login\.tailscale\.com/a/[A-Za-z0-9]{1,64}")
_FULL_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2,4}ts\.net")


class WebNameError(ValueError):
    """A change of the name is not allowed. The code is stable and public."""

    def __init__(self, code: str, status: int = 409) -> None:
        self.code, self.status = code, status
        super().__init__(code)


class Step(StrEnum):
    """What a person can do next. Everything else is a detail of the message."""

    # This installation has no publisher.
    OFF = "off"
    # Nobody asked for the name yet.
    NEW = "new"
    # The publisher does not answer.
    STOPPED = "stopped"
    # A person must approve BunnyUI at Tailscale. The link may still be on its way.
    APPROVE = "approve"
    # The sign-in ended or never finished, so it takes another press.
    AGAIN = "again"
    # BunnyUI goes on by itself, perhaps after something at Tailscale has changed.
    WAIT = "wait"
    READY = "ready"


def sign_in_link(value: str | None) -> str | None:
    return value if value is not None and _LINK.fullmatch(value) else None


def full_name(value: str | None) -> str | None:
    return value if value is not None and _FULL_NAME.fullmatch(value) else None


@dataclass(frozen=True)
class WebNameReport:
    """What the publisher, or the keeper in its place, says about the name."""

    state: str
    code: str | None = None
    full_name: str | None = None
    sign_in_url: str | None = None
    expires_at: datetime | None = None
    retry_at: datetime | None = None
    # The Tailscale account that approved the device.
    account: str | None = None


@dataclass(frozen=True)
class StoredWebName:
    revision: int
    label: str
    removing: bool = False
    # The revision with the last press that asked for a sign-in, and the database that it was in.
    sign_in_revision: int | None = None
    sign_in_at: datetime | None = None
    sign_in_epoch: str | None = None
    report: WebNameReport | None = None
    observed_at: datetime | None = None

    def press(self, epoch: str, now: datetime) -> int:
        """Return the press that still counts, or 0. An old one must start nothing."""
        if self.sign_in_revision is None or self.sign_in_at is None or self.sign_in_epoch != epoch:
            return 0
        return self.sign_in_revision if now - self.sign_in_at < SIGN_IN_PERIOD else 0


@dataclass(frozen=True)
class WebNameLink:
    text: str
    url: str


@dataclass(frozen=True)
class WebName:
    """The name as the page shows it, with the sentences that belong to its step."""

    step: Step
    # 0 if nobody asked for the name yet.
    revision: int = 0
    label: str = DEFAULT_LABEL
    message: str | None = None
    link: WebNameLink | None = None
    # A command that helps on the computer that runs BunnyUI.
    command: str | None = None
    sign_in_url: str | None = None
    # The whole address, which also works when it has another name than the one asked for.
    address: str | None = None
    account: str | None = None
    # When Tailscale ends the sign-in, and whether that is soon.
    expires_at: datetime | None = None
    expires_soon: bool = False


_AGAIN = {
    None: "BunnyUI is not in your Tailscale network. Approve it to use its address.",
    "expired": "Tailscale ended the sign-in of BunnyUI. Approve it again to keep the address.",
    "removed": "BunnyUI is no longer in your Tailscale network. Approve it again to add it.",
    "late": "Nobody approved BunnyUI within 30 minutes. Start again to get a new link.",
    "state_not_writable": "BunnyUI cannot save its Tailscale sign-in on this computer's disk.",
}
_CONNECTING = {
    "certificate": "Tailscale is getting a certificate for the address. This can take a minute.",
    "tailscale_unreachable": "BunnyUI cannot reach Tailscale. It tries again by itself.",
    "start_failed": "The Tailscale part of BunnyUI did not start. It tries again by itself.",
    "listen_failed": "The address cannot open. BunnyUI tries again by itself.",
    "page_not_ready": "The address is waiting for the BunnyUI page to start.",
}


def _missing(stored: StoredWebName, report: WebNameReport, now: datetime) -> WebName | None:
    """Name the one thing that a person can change at Tailscale."""
    label = stored.label
    match report.state:
        case "needs_approval":
            message = f"An administrator of your Tailscale network must approve {label}."
            link = WebNameLink("Open machines at Tailscale", MACHINES)
        case "no_magic_dns":
            message = "Turn on MagicDNS at Tailscale, so that your devices find the name."
            link = WebNameLink("Open DNS settings at Tailscale", DNS)
        case "no_https":
            message = "Turn on HTTPS certificates at Tailscale, so that the page is encrypted."
            link = WebNameLink("Open DNS settings at Tailscale", DNS)
        case "no_certificate":
            wait = report.retry_at - now if report.retry_at is not None else timedelta()
            minutes = max(1, round(wait / timedelta(minutes=1)))
            when = "1 minute" if minutes == 1 else f"{minutes} minutes"
            message = f"Tailscale could not get a certificate. BunnyUI tries again in {when}."
            link = None
        case _:
            return None
    return WebName(Step.WAIT, stored.revision, label, message, link)


def describe(stored: StoredWebName | None, now: datetime, command: str | None) -> WebName:
    """Say what comes next. An old report counts as none, so that it never claims too much."""
    if stored is None:
        return WebName(Step.NEW)
    revision, label, report = stored.revision, stored.label, stored.report
    fresh = stored.observed_at is not None and now - stored.observed_at <= STATUS_LIFETIME
    if report is None or not fresh or report.state == "unavailable":
        if stored.observed_at is None:
            # The connectors look every few seconds.
            return WebName(Step.WAIT, revision, label, "BunnyUI is starting the connection.")
        stopped = "The Tailscale part of BunnyUI is not running."
        return WebName(Step.STOPPED, revision, label, stopped, command=command)
    if stored.removing:
        return WebName(Step.WAIT, revision, label, "BunnyUI is leaving your Tailscale network.")
    if report.state == "waiting_for_approval":
        return WebName(Step.APPROVE, revision, label, sign_in_url=sign_in_link(report.sign_in_url))
    if report.state == "sign_in":
        message = _AGAIN.get(report.code, _AGAIN[None])
        return WebName(Step.AGAIN, revision, label, message)
    if missing := _missing(stored, report, now):
        return missing
    name = full_name(report.full_name)
    if report.state != "ready" or name is None:
        message = _CONNECTING.get(report.code or "", "BunnyUI is connecting to Tailscale.")
        return WebName(Step.WAIT, revision, label, message)
    taken = name.split(".", 1)[0] != label
    return WebName(
        Step.READY,
        revision,
        label,
        f"Another device already has the name {label}, so Tailscale added a number."
        if taken
        else None,
        WebNameLink("Open machines at Tailscale", MACHINES),
        address=f"https://{name}",
        account=report.account,
        expires_at=report.expires_at,
        expires_soon=report.expires_at is not None and report.expires_at - now <= EXPIRY_WARNING,
    )
