"""The name of the web page in a private Tailscale network.

A person adds it through a sign-in page of Tailscale, so that the device belongs to that
person. BunnyUI starts such a sign-in only after a press, and never because a row exists.
"""

import re
from collections.abc import Iterator
from dataclasses import dataclass, replace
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
    # Tailscale has no device of this name yet, so leaving ends nothing.
    fresh: bool = False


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
    paragraphs: tuple[str, ...] = ()
    # The one page at Tailscale that helps here.
    link: WebNameLink | None = None
    # A command that helps on the computer that runs BunnyUI.
    command: str | None = None
    # The whole address, which also works when it has another name than the one asked for.
    address: str | None = None
    # The Tailscale account whose devices can also use a radio through a name that works.
    web_account: str | None = None
    # The sign-in has ended or ends soon, which the person should see on other pages too.
    notice: bool = False
    # Tailscale has no device of this name yet, so the person can cancel without a question.
    fresh: bool = False


_START = "Open BunnyUI on your other devices"
_INTRODUCTION = (
    (
        "Tailscale is a private network for your own devices, and free for personal use. BunnyUI "
        "joins it with the name below. Nobody on the public internet can open the page, and you "
        "still sign in to BunnyUI."
    ),
    "This name and the name of your Tailscale network go into a public list of certificates.",
)
_APPROVE = "Approve BunnyUI in Tailscale"
_HOW_TO_APPROVE = (
    (
        "Sign in to Tailscale with the account that you use on your phone, or create one. Then "
        "approve BunnyUI there. This continues by itself."
    ),
    "Keep the link to yourself. Whoever opens it can add BunnyUI to their own network.",
)
ON_YOUR_PHONE = (
    "On your phone, install Tailscale, and sign in with the same account. Then scan this code, "
    "or enter the whole address."
)
_SOON = "This takes a few seconds."
# The one thing that a person can change at Tailscale.
_MISSING = {
    "needs_approval": (
        "An administrator of your Tailscale network must approve {label}.",
        WebNameLink("Open machines at Tailscale", MACHINES),
    ),
    "no_magic_dns": (
        "Turn on MagicDNS at Tailscale, so that your devices find the name.",
        WebNameLink("Open DNS settings at Tailscale", DNS),
    ),
    "no_https": (
        "Turn on HTTPS certificates at Tailscale, so that the page is encrypted.",
        WebNameLink("Open DNS settings at Tailscale", DNS),
    ),
}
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
    "rename_failed": "BunnyUI could not change the name in Tailscale. It tries again by itself.",
    "listen_failed": "The address cannot open. BunnyUI tries again by itself.",
    "page_not_ready": "The address is waiting for the BunnyUI page to start.",
}


def unavailable(command: str) -> WebName:
    said = "BunnyUI runs without its Tailscale part. This command adds it:"
    return WebName(Step.OFF, _START, paragraphs=(said,), command=command)


def unnamed(label: str = DEFAULT_LABEL) -> WebName:
    return WebName(Step.NEW, _START, label=label, paragraphs=_INTRODUCTION)


def describe(stored: StoredWebName | None, now: datetime, command: str | None) -> WebName:
    """Say what comes next. An old report counts as none, so that it never claims too much."""
    if stored is None:
        return unnamed()
    revision, label, report = stored.revision, stored.label, stored.report
    fresh = report is not None and report.fresh

    def shown(step: Step, title: str, *paragraphs: str) -> WebName:
        return WebName(step, title, revision, label, paragraphs, fresh=fresh)

    if stored.observed_at is None:
        # A backup has no report. The connectors write one within seconds.
        return shown(Step.WAIT, "Connecting to Tailscale", _SOON)
    old = now - stored.observed_at > STATUS_LIFETIME
    if report is None or old or report.state == "unavailable":
        # The one thing left to do for a name that leaves is the same command.
        step = Step.LEAVE if stored.removing else Step.STOPPED
        said = "Your address does not work now. This command starts it again:"
        stopped = shown(step, "The Tailscale part is not running", said)
        return replace(stopped, command=command)
    if stored.removing:
        return shown(Step.LEAVE, "Leaving Tailscale", _SOON)
    if report.state == "waiting_for_approval":
        url = sign_in_link(report.sign_in_url)
        if url is None:
            said = f"Getting a link from Tailscale. {_SOON}"
            return shown(Step.WAIT, _APPROVE, _CONNECTING.get(report.code or "", said))
        link = WebNameLink("Open Tailscale", url)
        return replace(shown(Step.APPROVE, _APPROVE, *_HOW_TO_APPROVE), link=link)
    if report.state == "sign_in":
        again = shown(Step.AGAIN, _APPROVE, _AGAIN.get(report.code, _AGAIN[None]))
        return replace(again, notice=report.code == "expired")
    if report.state in _MISSING:
        message, link = _MISSING[report.state]
        missing = shown(Step.WAIT, "One thing is missing", message.format(label=label))
        return replace(missing, link=link)
    if report.state == "no_certificate":
        wait = report.retry_at - now if report.retry_at is not None else timedelta()
        minutes = max(1, round(wait / timedelta(minutes=1)))
        when = "1 minute" if minutes == 1 else f"{minutes} minutes"
        said = f"Tailscale could not get a certificate. BunnyUI tries again in {when}."
        return shown(Step.WAIT, "The certificate is not ready yet", said)
    name = full_name(report.full_name)
    if report.state != "ready" or name is None:
        return shown(
            Step.WAIT, "Connecting to Tailscale", _CONNECTING.get(report.code or "", _SOON)
        )
    expires = report.expires_at
    soon = expires is not None and expires - now <= EXPIRY_WARNING
    title = (
        "Your Tailscale sign-in ends soon" if soon else "BunnyUI is ready for your other devices"
    )
    return replace(
        shown(Step.READY, title, ON_YOUR_PHONE, *_facts(name, label, report)),
        link=WebNameLink("Open machines at Tailscale", MACHINES) if expires is not None else None,
        address=f"https://{name}",
        web_account=report.account,
        notice=soon,
    )


def _facts(name: str, label: str, report: WebNameReport) -> Iterator[str]:
    """Say what a person should know about an address that works."""
    device = name.split(".", 1)[0]
    if device != label and not re.fullmatch(rf"{re.escape(label)}-[0-9]+", device):
        # A name that a person gave to the device at Tailscale stays there.
        yield f"At Tailscale, this device has the name {device}, and not {label}."
    elif device != label:
        yield f"Another device already has the name {label}, so this one is {device}."
    if report.account is not None:
        yield f"Approved by {report.account}."
    if report.expires_at is not None:
        day = f"{report.expires_at:%B} {report.expires_at.day}, {report.expires_at.year}"
        yield (
            f"Tailscale ends this sign-in on {day}. To keep the address, open your machines at "
            f"Tailscale, and choose Disable key expiry for {device}."
        )
