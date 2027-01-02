"""What the page says about the name in each situation, and who may see it."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.web_name import (
    SIGN_IN_PERIOD,
    Step,
    StoredWebName,
    WebName,
    WebNameError,
    WebNameReport,
    describe,
    full_name,
    sign_in_link,
)
from bunnyui.runtime.qr_code import draw_qr_code
from bunnyui.services.web_name import WebNameService

NOW = datetime(2027, 1, 10, 12, tzinfo=UTC)
LINK = "https://login.tailscale.com/a/fictional1"
FULL = "bunnyui.fictional.ts.net"
STORED = StoredWebName(3, "bunnyui", observed_at=NOW)
READY = WebNameReport("ready", None, FULL, expires_at=NOW + timedelta(days=180), account="owner")
ADMIN = Principal("one", "session", "owner", frozenset({"admin"}))


def words(shown: WebName) -> str:
    return "\n".join(shown.paragraphs)


def said(state: str, code: str | None = None, **values: Any) -> StoredWebName:
    return replace(STORED, report=WebNameReport(state, code, **values))


@pytest.mark.parametrize(
    ("link", "accepted"),
    [
        (LINK, True),
        ("http://login.tailscale.com/a/fictional1", False),
        ("https://login.tailscale.com.evil.example/a/fictional1", False),
        ("https://login.tailscale.com/a/fictional1?next=evil", False),
        ("https://login.tailscale.com/a/", False),
        ("https://login.tailscale.com/admin", False),
        ("https://evil.example/a/fictional1", False),
        (None, False),
    ],
)
def test_only_a_sign_in_page_of_tailscale_becomes_a_button(
    link: str | None, accepted: bool
) -> None:
    assert sign_in_link(link) == (link if accepted else None)
    shown = describe(said("waiting_for_approval", sign_in_url=link), NOW, None)
    assert shown.step is (Step.APPROVE if accepted else Step.WAIT)
    assert (shown.link.url if shown.link is not None else None) == (link if accepted else None)


@pytest.mark.parametrize("name", ["evil.example", "ts.net", "a.ts.net.evil.example", "A.b.ts.net"])
def test_only_a_name_of_a_tailnet_becomes_an_address(name: str) -> None:
    assert full_name(name) is None
    shown = describe(said("ready", full_name=name), NOW, None)
    assert (shown.step, shown.address) == (Step.WAIT, None)


@pytest.mark.parametrize(
    ("state", "code", "step", "text"),
    [
        ("sign_in", None, Step.AGAIN, "Approve it"),
        ("sign_in", "expired", Step.AGAIN, "ended the sign-in"),
        ("sign_in", "removed", Step.AGAIN, "no longer"),
        ("sign_in", "late", Step.AGAIN, "30 minutes"),
        ("connecting", "certificate", Step.WAIT, "certificate"),
        ("connecting", "tailscale_unreachable", Step.WAIT, "cannot reach Tailscale"),
        ("connecting", None, Step.WAIT, "a few seconds"),
        ("waiting_for_approval", "tailscale_unreachable", Step.WAIT, "cannot reach Tailscale"),
        ("needs_approval", None, Step.WAIT, "administrator"),
        ("no_magic_dns", None, Step.WAIT, "MagicDNS"),
        ("no_https", None, Step.WAIT, "HTTPS certificates"),
        ("no_certificate", None, Step.WAIT, "tries again in 5 minutes"),
        ("unavailable", "publisher_absent", Step.STOPPED, "starts it again"),
    ],
)
def test_each_state_has_one_sentence(state: str, code: str | None, step: Step, text: str) -> None:
    shown = describe(said(state, code, retry_at=NOW + timedelta(minutes=5)), NOW, "the command")
    assert shown.step is step and text in words(shown)
    assert shown.address is None
    linked = state in {"needs_approval", "no_magic_dns", "no_https"}
    assert (shown.link is not None) is linked
    assert shown.link is None or shown.link.url.startswith("https://console.tailscale.com/admin/")
    assert shown.command == ("the command" if step is Step.STOPPED else None)


def test_a_ready_name_has_its_address_and_the_end_of_the_sign_in() -> None:
    shown = describe(replace(STORED, report=READY), NOW, None)
    assert (shown.step, shown.address, shown.notice) == (Step.READY, f"https://{FULL}", False)
    assert "Approved by owner." in words(shown) and "Another device" not in words(shown)
    assert "ends this sign-in on July 9, 2027. To keep the address" in words(shown)
    soon = replace(READY, expires_at=NOW + timedelta(days=13))
    shown = describe(replace(STORED, report=soon), NOW, None)
    assert shown.notice and shown.title == "Your Tailscale sign-in ends soon"
    never = replace(READY, expires_at=None)
    shown = describe(replace(STORED, report=never), NOW, None)
    assert not shown.notice and shown.link is None and "ends this" not in words(shown)
    # A person who is away never sees it, so the mark stays after the end.
    assert describe(said("sign_in", "expired"), NOW, None).notice
    assert not describe(said("sign_in", "late"), NOW, None).notice


def test_a_name_that_was_taken_still_works() -> None:
    other = replace(READY, full_name="bunnyui-1.fictional.ts.net")
    shown = describe(replace(STORED, report=other), NOW, None)
    assert shown.step is Step.READY and shown.address == "https://bunnyui-1.fictional.ts.net"
    assert "already has the name bunnyui" in words(shown)


def test_a_name_given_by_hand_at_tailscale_blames_no_other_device() -> None:
    for given in "roof", "bunnyui-roof":
        report = replace(READY, full_name=f"{given}.fictional.ts.net")
        shown = describe(replace(STORED, report=report), NOW, None)
        assert shown.step is Step.READY and shown.address == f"https://{given}.fictional.ts.net"
        assert f"this device has the name {given}, and not bunnyui" in words(shown)
        assert "Another device" not in words(shown)


def test_an_old_report_claims_nothing() -> None:
    later = NOW + timedelta(seconds=31)
    for report in (READY, WebNameReport("waiting_for_approval", sign_in_url=LINK)):
        shown = describe(replace(STORED, report=report), later, "the command")
        assert shown.step is Step.STOPPED
        assert shown.address is None and shown.link is None


def test_a_name_that_leaves_cannot_be_removed_twice() -> None:
    for state in ("connecting", "unavailable"):
        shown = describe(replace(said(state), removing=True), NOW, "the command")
        assert shown.step is Step.LEAVE and (shown.command is None) is (state == "connecting")


def test_a_press_counts_once_for_its_database_and_its_time() -> None:
    assert STORED.press("here", NOW) == 0
    pressed = replace(STORED, sign_in_revision=2, sign_in_at=NOW, sign_in_epoch="here")
    assert pressed.press("here", NOW) == 2
    assert pressed.press("restored", NOW) == 0
    assert pressed.press("here", NOW + SIGN_IN_PERIOD) == 0


class Repository:
    def __init__(self, stored: StoredWebName | None = None, used: str = "") -> None:
        self.stored, self.used = stored, used
        self.saved: list[tuple[int, str, bool]] = []
        self.removed: list[int] = []

    def web_name(self) -> StoredWebName | None:
        return self.stored

    def label_used(self, label: str) -> bool:
        return label == self.used

    def save(self, revision: int, label: str, sign_in: bool, actor: str, request_key: str) -> None:
        assert actor == "session:one"
        self.saved.append((revision, label, sign_in))

    def remove(self, revision: int, actor: str, request_key: str) -> None:
        self.removed.append(revision)


def service(repository: Repository, available: bool = True) -> WebNameService:
    return WebNameService(repository, draw_qr_code, available=available, clock=lambda: NOW)


def test_only_the_browser_of_an_administrator_gets_in() -> None:
    subject = service(Repository(said("waiting_for_approval", sign_in_url=LINK)))
    key = Principal("two", "credential", "program", frozenset({"admin"}))
    viewer = Principal("one", "session", "viewer", frozenset({"observe:read"}))
    uses: tuple[Callable[[Principal], object], ...] = (
        subject.web_name,
        lambda who: subject.save(who, 0, "bunnyui", True, "key"),
        lambda who: subject.remove(who, 1, "key"),
        subject.qr_code,
    )
    for principal, code in ((key, "browser_session_required"), (viewer, "permission_denied")):
        for use in uses:
            with pytest.raises(AuthError) as error:
                use(principal)
            assert error.value.code == code


def test_without_a_publisher_the_page_names_the_command() -> None:
    subject = service(Repository(), available=False)
    shown = subject.web_name(ADMIN)
    assert shown.step is Step.OFF
    assert shown.command is not None and shown.command.endswith("up --tailscale")
    with pytest.raises(WebNameError, match="web_name_unavailable"):
        subject.save(ADMIN, 0, "bunnyui", True, "key")


def test_the_proposed_name_avoids_the_one_of_a_radio() -> None:
    assert service(Repository()).web_name(ADMIN).label == "bunnyui"
    assert service(Repository(used="bunnyui")).web_name(ADMIN).label == "bunnyui-web"


def test_a_name_is_cleaned_before_it_is_stored() -> None:
    repository = Repository()
    service(repository).save(ADMIN, 0, "  BunnyUI ", True, "key")
    assert repository.saved == [(0, "bunnyui", True)]
    with pytest.raises(ValueError, match="invalid_publication_label"):
        service(repository).save(ADMIN, 0, "bunny.ui", True, "key")


def test_the_code_draws_the_address_and_nothing_else() -> None:
    with pytest.raises(WebNameError, match="web_name_not_ready"):
        service(Repository(said("connecting"))).qr_code(ADMIN)
    drawn = service(Repository(replace(STORED, report=READY))).qr_code(ADMIN)
    assert drawn.startswith(b"<svg") and b"<script" not in drawn
    other = replace(READY, full_name="ridge.fictional.ts.net")
    assert drawn != service(Repository(replace(STORED, report=other))).qr_code(ADMIN)
