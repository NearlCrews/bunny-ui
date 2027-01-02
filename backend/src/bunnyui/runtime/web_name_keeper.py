"""Tell the publisher about the name of the web page, and store what it says about it.

The publication keeper owns the connection to the publisher. This part needs no stored key,
because a person approves the device at Tailscale.
"""

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Any

from bunnyui.domain.observations import utc_now
from bunnyui.domain.web_name import StoredWebName, WebNameReport, full_name, sign_in_link
from bunnyui.ports.web_name import WebNameRuntime

REPORT_SECONDS = 5.0
# What the publisher can say. Anything else is a version that differs.
STATES = frozenset(
    {
        "off",
        "sign_in",
        "waiting_for_approval",
        "connecting",
        "needs_approval",
        "no_magic_dns",
        "no_https",
        "no_certificate",
        "ready",
    }
)
ABSENT = WebNameReport("unavailable", "publisher_absent")


def _text(value: object, maximum: int = 255) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= maximum else None


def _moment(value: object) -> datetime | None:
    text = _text(value, 40)
    moment = datetime.fromisoformat(text) if text is not None else None
    return moment if moment is not None and moment.tzinfo is not None else None


class WebNameKeeper:
    def __init__(self, runtime: WebNameRuntime, clock: Callable[[], datetime] = utc_now) -> None:
        self._runtime, self._clock = runtime, clock
        self._wanted: StoredWebName | None = None
        self._epoch = ""
        # The revision that the publisher followed, its report, and whether nothing is left.
        self._seen: tuple[int, WebNameReport, bool] | None = None
        self._reported: tuple[float, int, WebNameReport] | None = None

    async def plan(self, epoch: str) -> dict[str, object] | None:
        """Read what is wanted, and return what the publisher needs to know of it."""
        self._wanted, self._epoch = await asyncio.to_thread(self._runtime.wanted), epoch
        wanted = self._wanted
        if wanted is None:
            return None
        return {
            "revision": wanted.revision,
            "label": wanted.label,
            "state": "retire" if wanted.removing else "open",
            "sign_in": wanted.press(epoch, self._clock()),
        }

    def read(self, value: dict[str, Any] | None) -> None:
        """Take the report of the publisher. A wrong one raises, and ends the connection."""
        if value is None:
            self._seen = None
            return
        revision, state = value["revision"], value["state"]
        if type(revision) is not int or state not in STATES:
            raise ValueError("unknown report")
        report = WebNameReport(
            state,
            _text(value.get("code")),
            full_name(_text(value.get("full_name"))),
            sign_in_link(_text(value.get("sign_in_url"))),
            _moment(value.get("expires_at")),
            _moment(value.get("retry_at")),
            _text(value.get("account")),
            value.get("fresh") is True,
        )
        self._seen = revision, report, value.get("removed") is True

    def lost(self) -> None:
        self._seen = None

    async def store(self, connected: bool) -> None:
        wanted = self._wanted
        if wanted is None:
            self._reported = None
            return
        known, removed = wanted.report, False
        report = WebNameReport("connecting", fresh=known is not None and known.fresh)
        if not connected:
            report = ABSENT
        elif self._seen is not None and self._seen[0] == wanted.revision:
            _, report, removed = self._seen
        if wanted.removing and removed:
            await asyncio.to_thread(self._runtime.finish, wanted.revision, self._epoch)
            return
        now = asyncio.get_running_loop().time()
        last = self._reported
        if last is None or last[1:] != (wanted.revision, report) or now - last[0] >= REPORT_SECONDS:
            await asyncio.to_thread(self._runtime.report, wanted.revision, report, self._clock())
            self._reported = now, wanted.revision, report
