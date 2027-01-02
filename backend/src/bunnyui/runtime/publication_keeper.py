"""Tell the publisher which names to serve, and use the stored key where a name needs it.

The publisher holds the devices and no other secret. This keeper holds the stored key and no
device. It speaks to the publisher over a private socket, in lines of JSON.
"""

import asyncio
import json
import sys
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from threading import Event, Thread
from typing import Any, cast

from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import DRAIN_PERIOD, Publication, PublicationError
from bunnyui.domain.secrets import SecretError
from bunnyui.domain.sources import SourceError
from bunnyui.ports.publications import (
    PublicationPlan,
    PublicationRuntime,
    SealedAccessKey,
    TailnetReport,
)
from bunnyui.runtime.config import Config, ConfigError
from bunnyui.runtime.source_supervisor import secret_opener, source_process_lock
from bunnyui.runtime.tailscale_api import TailscaleApi, TailscaleError
from bunnyui.runtime.virtual_node_link import control_path, same_user
from bunnyui.runtime.web_name_keeper import WebNameKeeper
from bunnyui.services.publications import ACCESS_KEY_BINDING
from bunnyui.storage.database import Database
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.web_name import PostgresWebNameRepository
from sqlalchemy.exc import SQLAlchemyError

LOCK_NAME = "publications"
PLAN_SECONDS = 2.0
REPORT_SECONDS = 5.0
RETRY_SECONDS = 30.0
RESTART_SECONDS = 5.0
# The publisher reports every 5 seconds. One that is silent for this long may have stopped.
SILENCE_SECONDS = 20.0
CHECK_PERIOD = timedelta(hours=6)
RECHECK_PERIOD = timedelta(minutes=1)
# Why the port is closed while the publication uses the name of the web page.
WEB_NAME_CODES = frozenset({"web_name_not_connected", "other_account", "tagged"})
# What the publisher can say about one name. Anything else is a version that differs.
STATES = frozenset({"off", "waiting_for_key", "connecting", "connected", "expired", "removed"})


@dataclass(frozen=True)
class NameReport:
    """What the publisher observes about one name, for the revision that it follows."""

    id: str
    revision: int
    state: str
    code: str | None
    full_name: str | None
    device_id: str | None
    listening: bool
    needs_key: bool
    drained: bool
    key_received: str | None

    @classmethod
    def read(cls, value: dict[str, Any]) -> NameReport:
        id, revision, state = value["id"], value["revision"], value["state"]
        if not isinstance(id, str) or type(revision) is not int or state not in STATES:
            raise ValueError("unknown report")
        return cls(
            id,
            revision,
            state,
            _text(value.get("code")),
            _text(value.get("full_name")),
            _text(value.get("device_id")),
            listening=value.get("listening") is True,
            needs_key=value.get("needs_key") is True,
            drained=value.get("drained") is True,
            key_received=_text(value.get("key_received")),
        )


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and 0 < len(value) <= 255 else None


class Keeper:
    """The decisions, which run in one event loop. Only `_work` calls Tailscale."""

    def __init__(
        self,
        runtime: PublicationRuntime,
        open_key: Callable[[SealedAccessKey], str],
        api: Callable[[str], TailscaleApi] = TailscaleApi,
        clock: Callable[[], datetime] = utc_now,
        web: WebNameKeeper | None = None,
    ) -> None:
        self._runtime, self._open_key, self._api = runtime, open_key, api
        self._clock, self._web = clock, web
        self._publisher: asyncio.StreamWriter | None = None
        self._reports: dict[str, NameReport] = {}
        self._told: object = None
        self._plan: PublicationPlan = PublicationPlan("", ())
        # Whether the name of the web page is there, which one of the publications can use.
        self._web_open = False
        self._access: SealedAccessKey = SealedAccessKey(0, "missing")
        # The revision for which the publisher handled a key or Tailscale refused an attempt.
        self._keyed: dict[str, int] = {}
        # A socket write is only an offer. Retry an unacknowledged offer after reconnect.
        self._offered: dict[str, int] = {}
        self._tag_refused: dict[str, int] = {}
        self._work: asyncio.Task[None] | None = None
        self._retry_at = 0.0
        self._reported: tuple[float, dict[str, TailnetReport]] = (float("-inf"), {})
        self.changed = asyncio.Event()

    # The publisher

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """Follow one publisher. A later one replaces it."""
        if not same_user(writer):
            writer.close()
            return
        if self._publisher is not None:
            self._publisher.close()
        self._publisher, self._told, self._reports = writer, None, {}
        self._offered.clear()
        self.changed.set()
        try:
            while True:
                async with asyncio.timeout(SILENCE_SECONDS):
                    line = await reader.readline()
                if not line or self._publisher is not writer:
                    return
                message = cast(dict[str, Any], json.loads(line))
                names = cast(list[dict[str, Any]], message["names"])
                self._reports = {item.id: item for item in map(NameReport.read, names)}
                for report in self._reports.values():
                    if report.key_received == self._plan.epoch:
                        self._keyed[report.id] = report.revision
                if self._web is not None:
                    self._web.read(message.get("web"))
                self.changed.set()
        except OSError, ValueError, KeyError, TypeError, AttributeError:
            return
        finally:
            writer.close()
            if self._publisher is writer:
                self._publisher, self._reports = None, {}
                if self._web is not None:
                    self._web.lost()
                self.changed.set()

    def _send(self, message: dict[str, object]) -> bool:
        if self._publisher is None or self._publisher.is_closing():
            return False
        self._publisher.write(json.dumps(message).encode() + b"\n")
        return True

    def close(self) -> None:
        if self._work is not None:
            self._work.cancel()
        if self._publisher is not None:
            self._publisher.close()

    # One step

    async def step(self) -> None:
        # A task that ends during these reads can have changed what they return, so the next
        # task waits for the reads of the next step.
        idle = self._work is None or self._work.done()
        plan = await asyncio.to_thread(self._runtime.plan)
        access = await asyncio.to_thread(self._runtime.sealed_access_key)
        if access.revision != self._access.revision:
            self._retry_at = 0.0
        if plan.epoch != self._plan.epoch:
            self._keyed.clear()
            self._offered.clear()
            self._tag_refused.clear()
        self._plan, self._access = plan, access
        web = await self._web.plan(plan.epoch) if self._web is not None else None
        self._web_open = web is not None and web["state"] == "open"
        self._tell(web)
        await self._record_devices()
        if idle:
            self._work = asyncio.create_task(self._next())
        await self._report()
        if self._web is not None:
            await self._web.store(self._publisher is not None)

    def _tell(self, web: dict[str, object] | None) -> None:
        names: list[dict[str, object]] = [
            {"id": item.id, "revision": item.revision, "label": item.label, "state": _wanted(item)}
            for item in self._plan.publications
            if item.web_account is None
        ]
        message: dict[str, object] = {"epoch": self._plan.epoch, "names": names}
        if web is not None:
            message["web"] = web | self._phone_port()
        if message != self._told and self._send({"plan": message}):
            self._told = message

    def _phone_port(self) -> dict[str, object]:
        """Say which radio apps reach through the name of the web page. It needs no key."""
        shared = (item for item in self._plan.publications if item.web_account is not None)
        item = min(shared, key=lambda candidate: candidate.retiring_since is not None, default=None)
        if item is None:
            return {}
        port = {"id": item.id, "revision": item.revision, "account": item.web_account}
        return {"phone": port | {"state": _wanted(item)}}

    async def _record_devices(self) -> None:
        for item in self._plan.publications:
            report = self._reports.get(item.id)
            if report is None or report.device_id is None:
                continue
            seen = self._plan.connected.get(item.id) == report.revision
            if (
                report.state == "connected" and not seen
                if report.device_id == item.device_id
                else item.id in self._plan.keyed
            ):
                await asyncio.to_thread(
                    self._runtime.record_device, item.id, report.device_id, report.revision
                )

    # The stored key

    async def _next(self) -> None:
        """Do at most one thing that needs Tailscale, so that a slow answer delays no report."""
        now = asyncio.get_running_loop().time()
        if now < self._retry_at:
            return
        with suppress(SQLAlchemyError):
            for item in self._plan.publications:
                if item.retiring_since is not None and self._drained(item):
                    await self._finish(item)
                    return
            if self._check_due():
                await self._check()
                return
            for item in self._plan.publications:
                if self._may_join(item) and self._access.state == "valid":
                    await self._join(item)
                    return

    # Each task keeps the key that it started with. Another one can replace it during a request,
    # and the answer says nothing about that one.

    def _token(self, access: SealedAccessKey) -> TailscaleApi:
        """Open the key for one task. A key that cannot be opened is as good as none."""
        if access.secret is None:
            raise TailscaleError("missing")
        try:
            return self._api(self._open_key(access))
        except SecretError, ConfigError, ValueError:
            raise TailscaleError("unreadable") from None

    async def _failed(self, access: SealedAccessKey, code: str) -> None:
        if code == "unreachable":
            self._retry_at = asyncio.get_running_loop().time() + RETRY_SECONDS
        if code in {"unreachable", "refused", "unreadable"}:
            await self._set_access(access, code, access.expires_at)

    async def _set_access(
        self, access: SealedAccessKey, state: str, expires_at: datetime | None
    ) -> None:
        now = self._clock()
        await asyncio.to_thread(
            self._runtime.report_access_key, access.revision, state, expires_at, now
        )
        if self._access.revision == access.revision:
            self._access = replace(access, state=state, expires_at=expires_at, checked_at=now)

    def _check_due(self) -> bool:
        access, now = self._access, self._clock()
        if access.secret is None:
            return False
        if access.expires_at is not None and access.expires_at <= now:
            return access.state != "expired"
        if access.state in {"refused", "expired"}:
            return False
        period = CHECK_PERIOD if access.state == "valid" else RECHECK_PERIOD
        return access.checked_at is None or now - access.checked_at >= period

    async def _check(self) -> None:
        access = self._access
        expires_at = access.expires_at
        if expires_at is not None and expires_at <= self._clock():
            await self._set_access(access, "expired", expires_at)
            return
        try:
            expires_at = await asyncio.to_thread(self._token(access).expiry)
        except TailscaleError as error:
            await self._failed(access, error.code)
            return
        expired = expires_at is not None and expires_at <= self._clock()
        await self._set_access(access, "expired" if expired else "valid", expires_at)

    # Names

    def _may_join(self, item: Publication) -> bool:
        """Say whether a new device may join for this name without another decision.

        A device that Tailscale removed, or that belongs to another copy of this database, must
        not return by itself. A person asks for that by saving the name again.
        """
        report = self._reports.get(item.id)
        return (
            item.web_account is None
            and _wanted(item) == "open"
            and report is not None
            and report.needs_key
            and report.revision == item.revision
            and self._keyed.get(item.id) != item.revision
            and self._offered.get(item.id) != item.revision
            and self._tag_refused.get(item.id) != item.revision
            and (
                item.device_id is None
                or item.revision > self._plan.connected.get(item.id, item.revision)
            )
        )

    async def _join(self, item: Publication) -> None:
        access = self._access
        try:
            api = self._token(access)
            if item.device_id is not None:
                # The lost device would keep the name, and the new one would receive a number.
                await asyncio.to_thread(api.delete_device, item.device_id)
            key = await asyncio.to_thread(api.create_join_key, item.label)
        except TailscaleError as error:
            if error.code == "tag_refused":
                self._tag_refused[item.id] = item.revision
            elif error.code not in {"unreachable", "refused", "unreadable"}:
                # Another try gives the same answer, so it waits for a person.
                self._keyed[item.id] = item.revision
            await self._failed(access, error.code)
            return
        try:
            await asyncio.to_thread(self._runtime.record_key, item.id, item.revision)
        except PublicationError:
            # The name changed during the request. This key expires unused.
            return
        if self._send({"key": {"id": item.id, "revision": item.revision, "key": key}}):
            self._offered[item.id] = item.revision

    def _drained(self, item: Publication) -> bool:
        assert item.retiring_since is not None
        if item.web_account is not None and not self._web_open:
            return True
        report = self._reports.get(item.id)
        if report is not None and report.revision == item.revision and report.drained:
            return True
        return self._clock() - item.retiring_since >= DRAIN_PERIOD

    async def _finish(self, item: Publication) -> None:
        if item.web_account is not None:
            # Its device belongs to the web page and to a person, so nothing at Tailscale goes.
            await asyncio.to_thread(
                self._runtime.finish, item.id, "port_closed", self._plan.epoch, None
            )
            return
        # A device can have joined, and been recorded, since the step read its plan.
        plan = await asyncio.to_thread(self._runtime.plan)
        device_id = next((one.device_id for one in plan.publications if one.id == item.id), None)
        report = self._reports.get(item.id)
        reported = report.device_id if report is not None else None
        keyed = item.id in plan.keyed
        if keyed and reported not in {None, device_id}:
            # The next step records this device, and then it can be deleted.
            return
        result = "never_joined"
        if device_id is not None:
            access = self._access
            try:
                await asyncio.to_thread(self._token(access).delete_device, device_id)
                result = "deleted"
            except TailscaleError as error:
                await self._failed(access, error.code)
                if error.code == "unreachable":
                    return
                result = "device_left"
        settled = report is not None and report.revision == item.revision and report.drained
        if reported not in {None, device_id} or (keyed and not settled):
            # The publisher has a device that is not ours, or a join that nobody saw the end of.
            result = "device_left"
        if await asyncio.to_thread(self._runtime.finish, item.id, result, plan.epoch, device_id):
            self._send({"forget": {"id": item.id}})

    # Reports

    async def _report(self) -> None:
        now = asyncio.get_running_loop().time()
        reports = {item.id: self._describe(item) for item in self._plan.publications}
        at, last = self._reported
        if reports != last or now - at >= REPORT_SECONDS:
            await asyncio.to_thread(self._runtime.report_tailnet, reports, self._clock())
            self._reported = (now, reports)

    def _describe(self, item: Publication) -> TailnetReport:
        if self._publisher is None:
            return TailnetReport("unavailable", "publisher_absent")
        report = self._reports.get(item.id)
        if report is None or report.revision != item.revision:
            return TailnetReport("connecting")
        if report.code in WEB_NAME_CODES:
            # The page of the web name says why, and the other states say the rest.
            return TailnetReport("connecting", full_name=report.full_name)
        described = TailnetReport(report.state, report.code, report.full_name, report.listening)
        if not report.needs_key or _wanted(item) != "open":
            return described
        if self._tag_refused.get(item.id) == item.revision:
            return TailnetReport("tag_refused")
        if self._may_join(item):
            # Only the stored key is still in the way.
            if self._access.state in {"valid", "unchecked"}:
                return TailnetReport("connecting")
            return TailnetReport("waiting_for_key", f"access_key_{self._access.state}")
        if report.state == "waiting_for_key" and item.device_id is not None:
            return TailnetReport("removed", "device_state_missing")
        return described


def _wanted(item: Publication) -> str:
    if item.retiring_since is not None:
        return "retire"
    return "open" if item.wanted and not item.binding_changed else "closed"


class PublicationKeeper:
    """Run the keeper beside the source supervisor, and never let it end that process."""

    def __init__(
        self,
        config: Config,
        database: Database,
        ready: Callable[[], bool],
        api: Callable[[str], TailscaleApi] = TailscaleApi,
    ) -> None:
        self._config, self._database, self._ready, self._api = config, database, ready, api
        self._thread: Thread | None = None

    def start(self, stop: Event) -> None:
        # It also runs without a publisher, so that each name says that the publisher is absent.
        if self._config.fixture_mode or self._config.runtime_dir is None:
            return
        self._thread = Thread(
            target=self._run, args=(stop,), daemon=True, name="bunny-ui-publications"
        )
        self._thread.start()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _run(self, stop: Event) -> None:
        locked = False
        while not stop.wait(RESTART_SECONDS if locked else PLAN_SECONDS):
            if not self._ready():
                continue
            try:
                if not locked:
                    assert self._config.runtime_dir is not None
                    # Held until the process exits, so no second keeper can take the socket.
                    source_process_lock(self._config.runtime_dir / "locks", LOCK_NAME)
                    locked = True
                asyncio.run(self._follow(stop))
            except SourceError, OSError:
                continue
            except Exception as error:
                # Never the message, which could describe a key.
                event = {"event": "publication_keeper_failed", "error": type(error).__name__}
                print(json.dumps(event), file=sys.stderr)

    def _open(self, access: SealedAccessKey) -> str:
        assert access.secret is not None
        return secret_opener(self._config).open(access.secret, ACCESS_KEY_BINDING).decode("ascii")

    async def _follow(self, stop: Event) -> None:
        keeper = Keeper(
            PostgresPublicationRepository(self._database),
            self._open,
            self._api,
            web=WebNameKeeper(PostgresWebNameRepository(self._database)),
        )
        if self._config.publisher_dir is None:
            try:
                return await follow(keeper, stop)
            finally:
                keeper.close()
        path = control_path(self._config.publisher_dir)
        path.unlink(missing_ok=True)
        server = await asyncio.start_unix_server(keeper.serve, str(path))
        path.chmod(0o600)
        try:
            await follow(keeper, stop, path)
        finally:
            server.close()
            keeper.close()
            path.unlink(missing_ok=True)


async def follow(keeper: Keeper, stop: Event, path: Path | None = None) -> None:
    """Repeat the step. A database outage leaves the publisher with its last known plan."""
    while not stop.is_set():
        if path is not None and not path.exists():  # noqa: ASYNC240 (one fast local look)
            raise OSError("the control socket has gone")
        keeper.changed.clear()
        with suppress(SQLAlchemyError):
            await keeper.step()
        with suppress(TimeoutError):
            async with asyncio.timeout(PLAN_SECONDS):
                await keeper.changed.wait()
