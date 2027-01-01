"""The name of the web page in a private Tailscale network.

A person adds it through a sign-in page of Tailscale, so that the device belongs to that
person. BunnyUI starts such a sign-in only after a press, and never because a row exists.
"""

import re
from collections.abc import Iterator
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
    # BunnyUI signs out of Tailscale, and then the name is gone.
    LEAVE = "leave"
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
    title: str
    # 0 if nobody asked for the name yet.
    revision: int = 0
    label: str = DEFAULT_LABEL
    # An empty line separates two paragraphs.
    message: str = ""
    # The one page at Tailscale that helps here.
    link: WebNameLink | None = None
    # A command that helps on the computer that runs BunnyUI.
    command: str | None = None
    # The whole address, which also works when it has another name than the one asked for.
    address: str | None = None
    # The sign-in has ended or ends soon, which the person should see on other pages too.
    notice: bool = False


_START = "Open BunnyUI on your other devices"
_INTRODUCTION = (
    "Tailscale is a private network for your own devices, and free for personal use. BunnyUI "
    "joins it with the name below. Nobody on the public internet can open the page, and you "
    "still sign in to BunnyUI.\n\n"
    "This name and the name of your Tailscale network go into a public list of certificates."
)
_APPROVE = "Approve BunnyUI in Tailscale"
_HOW_TO_APPROVE = (
    "Sign in to Tailscale with the account that you use on your phone, or create one. Then "
    "approve BunnyUI there. This continues by itself.\n\n"
    "Keep the link to yourself. Whoever opens it can add BunnyUI to their own network."
)
_MISSING = "One thing is missing"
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
    title = _MISSING if link is not None else "The certificate is not ready yet"
    return WebName(Step.WAIT, title, stored.revision, label, message, link)


def unavailable(command: str) -> WebName:
    message = "BunnyUI runs without its Tailscale part. This command adds it:"
    return WebName(Step.OFF, _START, message=message, command=command)


def unnamed(label: str = DEFAULT_LABEL) -> WebName:
    return WebName(Step.NEW, _START, label=label, message=_INTRODUCTION)


def describe(stored: StoredWebName | None, now: datetime, command: str | None) -> WebName:
    """Say what comes next. An old report counts as none, so that it never claims too much."""
    if stored is None:
        return unnamed()
    revision, label, report = stored.revision, stored.label, stored.report

    def waiting(title: str, message: str) -> WebName:
        return WebName(Step.WAIT, title, revision, label, message)

    connecting = "Connecting to Tailscale"
    fresh = stored.observed_at is not None and now - stored.observed_at <= STATUS_LIFETIME
    if report is None or not fresh or report.state == "unavailable":
        if stored.observed_at is None:
            # A backup has no report. The connectors write one within seconds.
            return waiting(connecting, "This takes a few seconds.")
        title = "The Tailscale part is not running"
        message = "Your address does not work now. This command starts it again:"
        return WebName(Step.STOPPED, title, revision, label, message, command=command)
    if stored.removing:
        title, message = "Leaving Tailscale", "This takes a few seconds."
        return WebName(Step.LEAVE, title, revision, label, message)
    if report.state == "waiting_for_approval":
        url = sign_in_link(report.sign_in_url)
        if url is None:
            return waiting(_APPROVE, "Getting a link from Tailscale. This takes a few seconds.")
        link = WebNameLink("Open Tailscale", url)
        return WebName(Step.APPROVE, _APPROVE, revision, label, _HOW_TO_APPROVE, link)
    if report.state == "sign_in":
        message = _AGAIN.get(report.code, _AGAIN[None])
        expired = report.code == "expired"
        return WebName(Step.AGAIN, _APPROVE, revision, label, message, notice=expired)
    if missing := _missing(stored, report, now):
        return missing
    name = full_name(report.full_name)
    if report.state != "ready" or name is None:
        return waiting(connecting, _CONNECTING.get(report.code or "", "This takes a few seconds."))
    expires = report.expires_at
    soon = expires is not None and expires - now <= EXPIRY_WARNING
    return WebName(
        Step.READY,
        "Your Tailscale sign-in ends soon" if soon else "BunnyUI is ready for your other devices",
        revision,
        label,
        "\n\n".join(_facts(name, label, report, soon)),
        WebNameLink("Open machines at Tailscale", MACHINES) if expires is not None else None,
        address=f"https://{name}",
        notice=soon,
    )


def _facts(name: str, label: str, report: WebNameReport, soon: bool) -> Iterator[str]:
    """Say what a person should know about an address that works."""
    device, end = name.split(".", 1)[0], ""
    if report.expires_at is not None:
        day = f"{report.expires_at:%B} {report.expires_at.day}, {report.expires_at.year}"
        end = (
            f"Tailscale ends this sign-in on {day}. To keep the address, open your machines at "
            f"Tailscale, and choose Disable key expiry for {device}."
        )
    if soon:
        yield end
    yield (
        "On your phone, install Tailscale, and sign in with the same account. Then scan this "
        "code, or enter the whole address."
    )
    if device != label:
        yield f"Another device already has the name {label}, so this one is {device}."
    if report.account is not None:
        yield f"Approved by {report.account}."
    if end and not soon:
        yield end
