"""What the keeper asks of the publisher and of Tailscale, and what it reports."""

import asyncio
import json
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, sleep
from typing import Any

import pytest
from bunnyui.domain.publications import Publication, publication_state
from bunnyui.ports.publications import PortReport, PublicationPlan, SealedAccessKey
from bunnyui.runtime import publication_keeper
from bunnyui.runtime.config import Config
from bunnyui.runtime.publication_keeper import Keeper, PublicationKeeper, follow
from bunnyui.services.publications import ACCESS_KEY_BINDING
from bunnyui.storage.auth_tables import AuditRow
from sqlalchemy import select

from .conftest import Names
from .support import JOIN_KEY, TOKEN, FakeTailnet

pytestmark = pytest.mark.integration
DEVICE = "nOURSCNTRL"
JOINING = {
    "state": "connecting",
    "full_name": None,
    "device_id": None,
    "listening": False,
    "needs_key": False,
    "drained": False,
}


class FakePublisher:
    """It holds devices, follows the plan, and says what it observes."""

    def __init__(self, tailnet: FakeTailnet) -> None:
        self.tailnet = tailnet
        self.plans: list[dict[str, Any]] = []
        self.keys: list[dict[str, Any]] = []
        self.forgotten: list[str] = []
        self.devices: dict[str, str] = {}
        self.changes: dict[str, dict[str, Any]] = {}
        self.busy: set[str] = set()
        self.received: set[tuple[str, int]] = set()
        self.drop_next_offer = False
        # Names whose device is in Tailscale already, but not yet known to the publisher.
        self.joining: set[str] = set()

    async def connect(self, path: Path) -> None:
        reader, self.writer = await asyncio.open_unix_connection(str(path))
        self.reading = asyncio.create_task(self._read(reader))

    async def _read(self, reader: asyncio.StreamReader) -> None:
        while line := await reader.readline():
            message = json.loads(line)
            if "plan" in message:
                self.plans.append(message["plan"])
            elif "key" in message:
                key = message["key"]
                self.keys.append(key)
                if self.drop_next_offer:
                    self.drop_next_offer = False
                    self.writer.close()
                    return
                self.received.add((key["id"], key["revision"]))
                if key["key"] == JOIN_KEY:
                    device_id = f"{DEVICE}{len(self.keys)}"
                    self.devices[key["id"]] = device_id
                    self.changes.pop(key["id"], None)
                    self.tailnet.add(device_id, self._label(key["id"]))
            elif "forget" in message:
                self.forgotten.append(message["forget"]["id"])
                self.devices.pop(message["forget"]["id"], None)
            self.report()

    def _label(self, id: str) -> str:
        return next(item["label"] for item in self.plans[-1]["names"] if item["id"] == id)

    def report(self) -> None:
        names: list[dict[str, Any]] = []
        planned: list[dict[str, Any]] = self.plans[-1]["names"] if self.plans else []
        for item in planned:
            id, device_id = item["id"], self.devices.get(item["id"])
            joined, wanted = device_id is not None, item["state"] == "open"
            names.append(
                {
                    "id": id,
                    "revision": item["revision"],
                    "state": "connected" if joined else "waiting_for_key" if wanted else "off",
                    "full_name": f"{item['label']}.fictional-tailnet.ts.net" if joined else None,
                    "device_id": device_id,
                    "listening": joined and wanted,
                    "needs_key": wanted and not joined,
                    "drained": item["state"] == "retire" and id not in self.busy,
                    "key_received": self.plans[-1]["epoch"]
                    if (id, item["revision"]) in self.received
                    else None,
                    **self.changes.get(id, {}),
                    **(JOINING if joined and id in self.joining else {}),
                }
            )
        self.say({"names": names})

    def say(self, message: object) -> None:
        self.writer.write(json.dumps(message).encode() + b"\n")

    async def leave(self) -> None:
        self.writer.close()
        await asyncio.gather(self.reading, return_exceptions=True)


@dataclass
class Stage:
    names: Names
    path: Path
    keeper: Keeper
    tailnet: FakeTailnet
    publisher: FakePublisher
    opened: list[int] = field(default_factory=list[int])

    def state(self, item: Publication) -> tuple[str, str | None]:
        found = self.names.repository.publication(item.id)
        return publication_state(found, self.names.bench.clock.now), found.status.code

    async def until(self, predicate: Callable[[], bool], seconds: float = 8) -> None:
        async with asyncio.timeout(seconds):
            while not await asyncio.to_thread(predicate):
                await asyncio.sleep(0.02)

    async def becomes(self, item: Publication, state: str, code: str | None = None) -> None:
        try:
            await self.until(lambda: self.state(item) == (state, code))
        except TimeoutError:
            raise AssertionError((self.state(item), state, code)) from None

    async def settle(self) -> None:
        """Give the keeper time for several more steps, to see what it does not do."""
        await asyncio.sleep(0.5)

    def open_port(self, item: Publication) -> None:
        now = self.names.bench.clock.now
        self.names.repository.report_ports({item.id: PortReport(True)}, now)


@asynccontextmanager
async def stage(
    names: Names, *, publisher: bool = True, answers: bool = True
) -> AsyncGenerator[Stage]:
    tailnet, opened = FakeTailnet(), list[int]()
    if not answers:
        tailnet.answers.clear()

    def open_key(access: SealedAccessKey) -> str:
        assert access.secret is not None
        opened.append(access.revision)
        return names.opener.open(access.secret, ACCESS_KEY_BINDING).decode()

    stop = Event()
    with TemporaryDirectory(prefix="bunny-") as directory:
        path = Path(directory) / "control.sock"
        keeper = Keeper(names.repository, open_key, tailnet.api, names.bench.clock)
        server = await asyncio.start_unix_server(keeper.serve, str(path))
        running = asyncio.create_task(follow(keeper, stop, path))
        subject = Stage(names, path, keeper, tailnet, FakePublisher(tailnet), opened)
        if publisher:
            await subject.publisher.connect(path)
        try:
            yield subject
        finally:
            stop.set()
            tailnet.answers.set()
            await running
            keeper.close()
            server.close()
            if hasattr(subject.publisher, "writer"):
                await subject.publisher.leave()


@pytest.fixture(autouse=True)
def quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(publication_keeper, "PLAN_SECONDS", 0.05)
    monkeypatch.setattr(publication_keeper, "RETRY_SECONDS", 0.2)


type Scenario = Callable[[Stage], Coroutine[Any, Any, None]]


def play(names: Names, scenario: Scenario, *, publisher: bool = True, answers: bool = True) -> None:
    async def run() -> None:
        async with stage(names, publisher=publisher, answers=answers) as subject:
            await scenario(subject)

    asyncio.run(run())


def test_the_phone_port_prefers_the_first_active_shared_name(names: Names) -> None:
    class Plans(Keeper):
        def phone(self, *items: Publication) -> dict[str, object]:
            self._plan = PublicationPlan("fixture", items)
            return self._phone_port()

    keeper = Plans(names.repository, lambda _: "")
    ordinary = names.add(names.node())
    account = "owner@example.com"
    active = replace(ordinary, id="active", web_account=account)
    retiring = replace(active, id="old", retiring_since=names.bench.clock.now)
    port = {"account": account, "revision": 1}
    assert keeper.phone() == {}
    assert keeper.phone(ordinary, retiring) == {"phone": port | {"id": "old", "state": "retire"}}
    assert keeper.phone(retiring, active, replace(active, id="later")) == {
        "phone": port | {"id": "active", "state": "open"}
    }


def test_a_new_name_receives_one_key_and_is_published(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        s.open_port(item)
        await s.becomes(item, "published")
        found = names.repository.publication(item.id)
        assert found.device_id == f"{DEVICE}1" and names.repository.plan().connected[item.id] == 1
        assert [key["key"] for key in s.publisher.keys] == [JOIN_KEY]
        # The publisher receives the one-time key, and never the stored one.
        assert TOKEN not in json.dumps([s.publisher.plans, s.publisher.keys])
        await s.settle()
        assert len(s.tailnet.made("POST")) == 1
        assert names.repository.access_key().state == "valid"

    play(names, scenario)


def test_without_a_stored_key_the_name_waits_for_one(names: Names) -> None:
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "waiting_for_key", "access_key_missing")
        assert s.tailnet.calls == [] and s.opened == []
        names.store_key()
        await s.becomes(item, "port_closed")

    play(names, scenario)


def test_a_new_connection_receives_a_key_that_was_never_acknowledged(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        initial = s.publisher
        initial.drop_next_offer = True
        await initial.connect(s.path)
        await s.until(lambda: bool(initial.keys))
        await initial.leave()
        assert initial.received == set()
        s.publisher = FakePublisher(s.tailnet)
        await s.publisher.connect(s.path)
        await s.becomes(item, "port_closed")
        await s.settle()
        assert len(s.tailnet.made("POST")) == 2
        assert s.publisher.received == {(item.id, item.revision)}

    play(names, scenario, publisher=False)


def test_a_refused_key_is_not_tried_again_until_it_is_replaced(names: Names) -> None:
    names.store_key(TOKEN + "x")
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "waiting_for_key", "access_key_refused")
        await s.settle()
        assert len(s.tailnet.calls) == 1
        names.store_key()
        await s.becomes(item, "port_closed")

    play(names, scenario)


def test_a_key_that_was_read_before_its_refusal_is_not_tried_again(
    names: Names, monkeypatch: pytest.MonkeyPatch
) -> None:
    names.store_key(TOKEN + "x")
    item = names.add(names.node())
    read = names.repository.sealed_access_key

    async def scenario(s: Stage) -> None:
        late: list[str] = []

        def read_early() -> SealedAccessKey:
            access = read()
            if s.tailnet.calls and not late:
                late.append(access.state)
                s.tailnet.answers.set()
                while names.repository.access_key().state != "refused":
                    sleep(0.01)
                # The keeper also learns of the refusal before this older answer arrives.
                sleep(0.2)
            return access

        monkeypatch.setattr(names.repository, "sealed_access_key", read_early)
        await s.becomes(item, "waiting_for_key", "access_key_refused")
        await s.settle()
        assert late == ["unchecked"]
        assert len(s.tailnet.calls) == 1

    play(names, scenario, answers=False)


def test_an_expired_key_is_known_from_its_own_date(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.tailnet.expires = names.bench.clock.now + timedelta(days=1)
        await s.becomes(item, "port_closed")
        used = len(s.tailnet.calls)
        names.bench.clock.advance(86_401)
        await s.until(lambda: names.repository.access_key().state == "expired")
        # A name that is already connected does not need the key.
        await s.becomes(item, "port_closed")
        assert len(s.tailnet.calls) == used

    play(names, scenario)


def test_an_unreachable_service_is_tried_again(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "waiting_for_key", "access_key_unreachable")
        s.tailnet.unreachable = False
        names.bench.clock.advance(61)
        await s.becomes(item, "port_closed")

    async def broken(s: Stage) -> None:
        s.tailnet.unreachable = True
        await scenario(s)

    play(names, broken)


def test_a_refused_tag_waits_for_a_person(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.tailnet.refuses_tag = True
        await s.becomes(item, "tag_refused")
        await s.settle()
        assert len(s.tailnet.made("POST")) == 1
        s.tailnet.refuses_tag = False
        names.save(item)
        await s.becomes(item, "port_closed")

    play(names, scenario)


def test_a_removed_device_returns_only_when_a_person_asks(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        await s.until(lambda: item.id in names.repository.plan().connected)
        s.tailnet.devices.clear()
        s.publisher.changes[item.id] = {
            "state": "removed",
            "device_id": None,
            "listening": False,
            "needs_key": True,
        }
        s.publisher.report()
        await s.becomes(item, "removed")
        await s.settle()
        assert len(s.publisher.keys) == 1
        names.save(item)
        await s.becomes(item, "port_closed")
        assert names.repository.publication(item.id).device_id == f"{DEVICE}2"

    play(names, scenario)


def test_an_expired_device_is_deleted_before_its_successor_joins(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        await s.until(lambda: item.id in names.repository.plan().connected)
        s.publisher.changes[item.id] = {"state": "expired", "listening": False, "needs_key": True}
        s.publisher.report()
        await s.becomes(item, "expired")
        names.save(item)
        await s.becomes(item, "port_closed")
        assert s.tailnet.made("DELETE") == [f"/device/{DEVICE}1"]
        assert list(s.tailnet.devices) == [f"{DEVICE}2"]

    play(names, scenario)


def test_a_copy_without_the_devices_takes_nothing_from_the_original(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())
    names.join(item, DEVICE)

    async def scenario(s: Stage) -> None:
        s.tailnet.add(DEVICE, "ht-fictional")
        await s.becomes(item, "removed", "device_state_missing")
        await s.settle()
        assert list(s.tailnet.devices) == [DEVICE] and s.publisher.keys == []

    play(names, scenario)


def test_a_retired_name_drains_before_its_device_is_deleted(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        await s.until(lambda: item.id in names.repository.plan().connected)
        s.publisher.busy.add(item.id)
        names.retire(item)
        await s.until(lambda: s.publisher.plans[-1]["names"][0]["state"] == "retire")
        await s.settle()
        assert len(s.tailnet.devices) == 1 and s.publisher.forgotten == []
        s.publisher.busy.clear()
        s.publisher.report()
        await s.until(lambda: s.publisher.forgotten == [item.id])
        assert s.tailnet.devices == {} and names.repository.publications() == ()
        assert results(names, item) == ["deleted"]

    play(names, scenario)


@pytest.mark.parametrize("seen", [True, False])
def test_a_name_that_is_deleted_while_it_joins_leaves_no_unknown_device(
    names: Names, seen: bool
) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.publisher.joining.add(item.id)
        await s.until(lambda: len(s.publisher.keys) == 1)
        names.retire(item)
        await s.until(lambda: s.publisher.plans[-1]["names"][0]["state"] == "retire")
        await s.settle()
        assert len(names.repository.publications()) == 1 and len(s.tailnet.devices) == 1
        if seen:
            # The first report with the device also says that nobody uses it.
            s.publisher.joining.clear()
            s.publisher.report()
        else:
            names.bench.clock.advance(60)
        await s.until(lambda: names.repository.publications() == ())
        assert results(names, item) == ["deleted" if seen else "device_left"]
        assert len(s.tailnet.devices) == (0 if seen else 1)

    play(names, scenario)


def test_a_device_that_no_key_explains_is_never_deleted(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.tailnet.add(f"{DEVICE}9", "ht-other")
        s.publisher.devices[item.id] = f"{DEVICE}9"
        s.publisher.keys.clear()
        await s.settle()
        assert names.repository.publication(item.id).device_id is None
        names.retire(item)
        await s.until(lambda: names.repository.publications() == ())
        assert results(names, item) == ["device_left"]
        assert s.tailnet.made("DELETE") == [] and f"{DEVICE}9" in s.tailnet.devices

    async def first(s: Stage) -> None:
        await s.publisher.connect(s.path)
        await scenario(s)

    play(names, first, publisher=False)


def test_the_answer_about_an_old_key_is_not_stored_for_the_new_one(names: Names) -> None:
    names.store_key(TOKEN + "x")
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.until(lambda: len(s.tailnet.calls) == 1)
        names.store_key()
        await s.settle()
        s.tailnet.answers.set()
        # The old key was refused. The new one is checked and used.
        await s.becomes(item, "port_closed")
        assert names.repository.access_key().state == "valid"

    async def held(s: Stage) -> None:
        await s.publisher.connect(s.path)
        await scenario(s)

    play(names, held, publisher=False, answers=False)


def test_a_silent_publisher_is_not_believed(names: Names, monkeypatch: pytest.MonkeyPatch) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        monkeypatch.setattr(publication_keeper, "SILENCE_SECONDS", 0.3)
        s.publisher.report()
        await asyncio.wait_for(s.publisher.reading, 5)
        await s.becomes(item, "unavailable", "publisher_absent")

    play(names, scenario)


def test_a_long_session_cannot_keep_a_retired_name(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.publisher.busy.add(item.id)
        names.retire(item)
        await s.settle()
        names.bench.clock.advance(60)
        await s.until(lambda: names.repository.publications() == ())
        assert results(names, item) == ["never_joined"]

    play(names, scenario)


@pytest.mark.parametrize("stored", [True, False])
def test_a_device_that_cannot_be_deleted_is_recorded_as_left(names: Names, stored: bool) -> None:
    if stored:
        names.store_key()
    item = names.add(names.node())
    names.join(item, DEVICE)
    names.retire(item)

    async def scenario(s: Stage) -> None:
        # Someone gave this device another tag, so it is no longer only BunnyUI's.
        s.tailnet.add(DEVICE, "ht-fictional", "tag:bunnyui", "tag:server")
        names.bench.clock.advance(60)
        await s.until(lambda: names.repository.publications() == ())
        assert results(names, item) == ["device_left"] and DEVICE in s.tailnet.devices

    play(names, scenario)


def test_a_deletion_waits_while_tailscale_is_unreachable(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())
    names.join(item, DEVICE)
    names.retire(item)
    names.bench.clock.advance(60)

    async def scenario(s: Stage) -> None:
        s.tailnet.add(DEVICE, "ht-fictional")
        s.tailnet.unreachable = True
        await s.settle()
        assert len(names.repository.publications()) == 1
        s.tailnet.unreachable = False
        await s.until(lambda: names.repository.publications() == ())
        assert s.tailnet.devices == {}

    play(names, scenario, publisher=False)


def test_a_missing_publisher_is_named_and_a_new_one_continues(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "unavailable", "publisher_absent")
        assert s.tailnet.made("POST") == []
        await s.publisher.connect(s.path)
        await s.becomes(item, "port_closed")
        await s.publisher.leave()
        await s.becomes(item, "unavailable", "publisher_absent")
        await s.publisher.connect(s.path)
        await s.becomes(item, "port_closed")
        assert len(s.publisher.keys) == 1

    play(names, scenario, publisher=False)


def test_without_a_publisher_directory_a_name_does_not_stay_at_starting(
    names: Names, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An installation without the publisher service still needs an honest state."""
    monkeypatch.setattr(publication_keeper, "PLAN_SECONDS", 0.05)
    item, stop = names.add(names.node()), Event()
    config = Config(
        names.bench.database.engine.url, "unused", fixture_mode=False, runtime_dir=tmp_path
    )
    keeper = PublicationKeeper(config, names.bench.database, lambda: True)
    keeper.start(stop)
    try:
        deadline = monotonic() + 10
        while names.repository.publications()[0].status.tailnet != "unavailable":
            assert monotonic() < deadline
            sleep(0.05)
        found = names.repository.publications()[0]
        assert (found.id, found.status.code) == (item.id, "publisher_absent")
    finally:
        stop.set()
        keeper.join()


def test_a_later_publisher_replaces_the_first(names: Names) -> None:
    names.store_key()
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        await s.becomes(item, "port_closed")
        second = FakePublisher(s.tailnet)
        second.devices = dict(s.publisher.devices)
        await second.connect(s.path)
        await asyncio.wait_for(s.publisher.reading, 5)
        await s.becomes(item, "port_closed")
        await second.leave()

    play(names, scenario)


@pytest.mark.parametrize(
    "message",
    [
        [],
        {"names": 1},
        {"names": [{"id": "x"}]},
        {"names": [{"id": "x", "revision": True, "state": "connected"}]},
        {"names": [{"id": "x", "revision": 1, "state": "invented"}]},
    ],
)
def test_a_publisher_that_speaks_another_version_is_disconnected(
    names: Names, message: object
) -> None:
    item = names.add(names.node())

    async def scenario(s: Stage) -> None:
        s.publisher.say(message)
        await asyncio.wait_for(s.publisher.reading, 5)
        await s.becomes(item, "unavailable", "publisher_absent")

    play(names, scenario)


def test_an_off_name_keeps_its_device_and_needs_no_key(names: Names) -> None:
    names.store_key()
    item = names.save(names.add(names.node()), wanted=False)

    async def scenario(s: Stage) -> None:
        await s.settle()
        assert s.publisher.plans[-1]["names"][0]["state"] == "closed"
        assert s.publisher.keys == [] and s.state(item) == ("off", None)

    play(names, scenario)


def results(names: Names, item: Publication) -> list[str | None]:
    with names.bench.database.session() as session:
        rows = session.scalars(
            select(AuditRow).where(
                AuditRow.target_id == item.id, AuditRow.action == "publication.finish"
            )
        )
        return [row.result for row in rows]
