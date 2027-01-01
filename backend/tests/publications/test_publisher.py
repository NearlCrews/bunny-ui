"""The whole path of a name: database, keeper, publisher program, tailnet, and session service.

The publisher is the real program. The tailnet, its API, its phones, and the radio are
fictional, and everything stays on this computer.
"""

import asyncio
import json
import os
import shutil
import subprocess
import urllib.parse
import urllib.request
from collections.abc import AsyncGenerator, Callable, Coroutine
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import Publication, publication_state
from bunnyui.ports.publications import SealedAccessKey
from bunnyui.runtime import publication_keeper, tailscale_api
from bunnyui.runtime.publication_keeper import Keeper, follow
from bunnyui.runtime.virtual_node_link import Hello, apps_path, control_path, socket_path
from bunnyui.runtime.virtual_node_process import serve
from bunnyui.runtime.virtual_node_server import VirtualNodeServer
from bunnyui.runtime.web_listeners import web_path
from bunnyui.runtime.web_name_keeper import WebNameKeeper
from bunnyui.services.publications import ACCESS_KEY_BINDING
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui.storage.web_name import PostgresWebNameRepository

from backend.tests.commands.test_command_repository import NETWORK, SOURCE
from backend.tests.virtual_node.app_client import App, eventually
from backend.tests.virtual_node.test_client_snapshot import capture, owned_handshake
from backend.tests.virtual_node.test_session_service import Source, free_port, text

from .conftest import Names

pytestmark = pytest.mark.integration
PUBLISHER = Path(__file__).resolve().parents[3] / "publisher"
# The only token that the fictional API accepts.
TOKEN = "tskey-api-kFictional1CNTRL-fictional"
SECONDS = 40


@dataclass(frozen=True)
class Programs:
    publisher: Path
    simulator: Path


@pytest.fixture(scope="session")
def programs(tmp_path_factory: pytest.TempPathFactory) -> Programs:
    go = shutil.which("go")
    assert go is not None, "The publisher tests need Go. See publisher/go.mod for the version."
    directory = tmp_path_factory.mktemp("publisher")
    subprocess.run(
        [go, "build", "-o", str(directory), ".", "./cmd/tailnet-simulator"],
        cwd=PUBLISHER,
        check=True,
    )
    return Programs(directory / "publisher", directory / "tailnet-simulator")


@dataclass
class Tailnet:
    """The controls of the simulator."""

    url: str

    def _get(self, action: str, **query: str) -> Any:
        address = f"{self.url}/simulator/{action}?{urllib.parse.urlencode(query)}"
        with urllib.request.urlopen(address, timeout=SECONDS) as response:
            return json.load(response)

    async def do(self, action: str, **query: str) -> Any:
        return await asyncio.to_thread(self._get, action, **query)

    async def labels(self) -> list[str]:
        return sorted(item["label"] for item in await self.do("devices"))

    async def made(self, method: str) -> list[str]:
        calls: list[str] = await self.do("calls")
        return [call for call in calls if call.startswith(method)]

    async def phone(self, name: str, phone: str = "phone") -> tuple[App, str]:
        door = await self.do("dial", phone=phone, name=name)
        return App(door["port"]), door["address"]


@dataclass
class World:
    names: Names
    programs: Programs
    sockets: Path
    state: Path
    tailnet: Tailnet
    source: Source
    server: VirtualNodeServer
    log: Path
    process: asyncio.subprocess.Process | None = None

    @property
    def repository(self) -> PostgresPublicationRepository:
        return self.names.repository

    def environment(self, state: Path | None = None) -> dict[str, str]:
        # A key of the environment must have no effect.
        return {
            "PATH": os.environ["PATH"],
            "HOME": str(self.sockets),
            "TS_AUTHKEY": "tskey-auth-fromTheEnvironment-notARealKey",
            "BUNNY_UI_PUBLISHER_DIR": str(self.sockets),
            "BUNNY_UI_PUBLISHER_STATE_DIR": str(state or self.state),
            "BUNNY_UI_PUBLISHER_CONTROL_URL": self.tailnet.url,
            "BUNNY_UI_PUBLISHER_PAGE": str(web_path(self.sockets)),
        }

    async def radio(self) -> None:
        """Connect the fictional radio, once the session service knows its virtual node."""
        await eventually(lambda: bool(self.server.statuses()))
        path, own = str(socket_path(self.sockets)), self.source.own
        reader, self.source.writer = await asyncio.open_unix_connection(path)
        self.source.reading = asyncio.create_task(self.source._read(reader))  # pyright: ignore[reportPrivateUsage]
        await self.source.send(Hello(SOURCE, own, 1, self.names.bench.epoch, NETWORK))
        await self.source.ready()
        await eventually(lambda: all(s.radio_ready for s in self.server.statuses().values()))

    async def start(self) -> None:
        with self.log.open("ab") as log:
            self.process = await asyncio.create_subprocess_exec(
                self.programs.publisher, env=self.environment(), stderr=log, stdout=log
            )

    async def stop(self, *, suddenly: bool = False) -> None:
        if self.process is not None:
            (self.process.kill if suddenly else self.process.terminate)()
            await self.process.wait()
            self.process = None

    async def command(self, action: str, given: bytes = b"", state: Path | None = None) -> bytes:
        process = await asyncio.create_subprocess_exec(
            self.programs.publisher,
            action,
            env=self.environment(state),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        output, error = await process.communicate(given)
        if process.returncode:
            raise RuntimeError(error.decode())
        return output

    def found(self, item: Publication) -> Publication:
        return self.repository.publication(item.id)

    async def becomes(self, item: Publication, state: str) -> Publication:
        found = item
        try:
            async with asyncio.timeout(SECONDS):
                while True:
                    found = await asyncio.to_thread(self.found, item)
                    if publication_state(found, utc_now()) == state:
                        return found
                    await asyncio.sleep(0.05)
        except TimeoutError:
            raise AssertionError((state, found, self.log.read_text())) from None

    async def gone(self, item: Publication) -> None:
        async with asyncio.timeout(SECONDS):
            while item.id in {one.id for one in await asyncio.to_thread(self._all)}:
                await asyncio.sleep(0.05)

    def _all(self) -> tuple[Publication, ...]:
        return self.repository.publications()


@asynccontextmanager
async def world(names: Names, programs: Programs) -> AsyncGenerator[World]:
    # Real reports need the real time.
    names.repository = PostgresPublicationRepository(names.bench.database)
    names.nodes = PostgresVirtualNodeRepository(names.bench.database)
    names.store_key(TOKEN)
    snapshot = capture(owned_handshake())
    names.bench.configure(expected_node_id=f"!{snapshot.own_node:08x}")

    def open_key(access: SealedAccessKey) -> str:
        assert access.secret is not None
        return names.opener.open(access.secret, ACCESS_KEY_BINDING).decode()

    stop, ended = Event(), asyncio.Event()
    with TemporaryDirectory(prefix="bunny-") as directory:
        sockets = Path(directory)
        simulator = await asyncio.create_subprocess_exec(
            programs.simulator, stdin=subprocess.PIPE, stdout=subprocess.PIPE
        )
        assert simulator.stdout is not None and simulator.stdin is not None
        url = (await simulator.stdout.readline()).decode().strip()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tailscale_api, "API", url + "/api/v2")
            patch.setattr(publication_keeper, "PLAN_SECONDS", 0.2)
            path = control_path(sockets)
            web = WebNameKeeper(PostgresWebNameRepository(names.bench.database))
            keeper = Keeper(names.repository, open_key, web=web)
            control = await asyncio.start_unix_server(keeper.serve, str(path))
            server = VirtualNodeServer(socket_path(sockets), published=apps_path(sockets))
            work = [
                asyncio.create_task(follow(keeper, stop, path)),
                asyncio.create_task(
                    serve(server, names.nodes, ended, names=names.repository, plan_seconds=0.2)
                ),
            ]
            await eventually(socket_path(sockets).exists)
            subject = World(
                names,
                programs,
                sockets,
                sockets / "state",
                Tailnet(url),
                Source(snapshot),
                server,
                sockets / "publisher.log",
            )
            await subject.start()
            try:
                yield subject
            finally:
                await subject.stop()
                stop.set()
                ended.set()
                await asyncio.gather(*work)
                if hasattr(subject.source, "writer"):
                    subject.source.writer.close()
                keeper.close()
                control.close()
                simulator.stdin.close()
                await simulator.wait()


type Scenario = Callable[[World], Coroutine[Any, Any, None]]


def play(names: Names, programs: Programs, scenario: Scenario) -> None:
    async def run() -> None:
        async with world(names, programs) as subject:
            await scenario(subject)

    asyncio.run(run())


def test_two_names_reach_their_own_virtual_node_and_survive_restarts(
    names: Names, programs: Programs
) -> None:
    async def scenario(w: World) -> None:
        nodes = [names.node(name, port=free_port()) for name in ("Ridge", "Valley")]
        ridge, valley = names.add(nodes[0], "ht-ridge"), names.add(nodes[1], "ht-valley")
        found = await w.becomes(ridge, "published")
        await w.becomes(valley, "published")
        await w.radio()
        assert found.status.full_name == "ht-ridge.fictional.ts.net"
        assert found.last_app_at is None and found.device_id is not None

        (phone, phone_at), (tablet, tablet_at) = (
            await w.tailnet.phone("ht-ridge"),
            await w.tailnet.phone("ht-ridge", "tablet"),
        )
        other, _ = await w.tailnet.phone("ht-valley", "tablet")
        async with phone, tablet, other:
            for app in (phone, tablet, other):
                await app.handshake()
            await w.source.radio(text("from the mesh", 72))
            await eventually(lambda: "from the mesh" in phone.texts())
            sessions = w.server.statuses()
            assert phone_at != tablet_at
            assert {item.address for item in sessions[nodes[0].id].sessions} == {
                phone_at,
                tablet_at,
            }
            assert {item.address for item in sessions[nodes[1].id].sessions} == {tablet_at}
        async with asyncio.timeout(SECONDS):
            while (await asyncio.to_thread(w.found, ridge)).last_app_at is None:
                await asyncio.sleep(0.05)

        await w.stop(suddenly=True)
        await w.becomes(ridge, "unavailable")
        await w.start()
        again = await w.becomes(ridge, "published")
        assert again.device_id == found.device_id
        phone, _ = await w.tailnet.phone("ht-ridge")
        async with phone:
            await phone.handshake()

        assert len(await w.tailnet.made("POST")) == 2
        assert await w.tailnet.made("DELETE") == []
        written = w.log.read_bytes() + b"".join(
            path.read_bytes() for path in w.state.rglob("*") if path.is_file()
        )
        assert TOKEN.encode() not in written and b"tskey-auth" not in written

    play(names, programs, scenario)


def test_a_name_changes_while_the_old_one_works_and_the_change_can_be_undone(
    names: Names, programs: Programs
) -> None:
    async def scenario(w: World) -> None:
        node = names.node(port=free_port())
        old = names.add(node, "ht-old")
        await w.becomes(old, "published")
        await w.radio()
        phone, _ = await w.tailnet.phone("ht-old")
        async with phone:
            await phone.handshake()
            # The first new name is given up, and the old one never stops.
            wrong = names.add(node, "ht-wrong", old)
            await w.becomes(wrong, "published")
            names.retire(await asyncio.to_thread(w.found, wrong), accept=True)
            await w.gone(wrong)
            assert await w.tailnet.labels() == ["ht-old"]

            new = names.add(node, "ht-new", old)
            await w.becomes(new, "published")
            moved, _ = await w.tailnet.phone("ht-new", "tablet")
            async with moved:
                await moved.handshake()
                await w.source.radio(text("on both names", 73))
                await eventually(lambda: "on both names" in phone.texts())
                await eventually(lambda: "on both names" in moved.texts())
                async with asyncio.timeout(SECONDS):
                    while (await asyncio.to_thread(w.found, new)).last_app_at is None:
                        await asyncio.sleep(0.05)
                names.retire(await asyncio.to_thread(w.found, old))
                await w.becomes(old, "retiring")
                # The app on the old name may finish, and then the name ends.
                await asyncio.sleep(1)
                assert not phone.closed
                await phone.__aexit__()
                await w.gone(old)
                assert await w.tailnet.labels() == ["ht-new"]
                await w.source.radio(text("only the new name", 74))
                await eventually(lambda: "only the new name" in moved.texts())
        await eventually(lambda: {path.name for path in (w.state / "names").iterdir()} == {new.id})

    play(names, programs, scenario)


def test_each_failure_in_tailscale_has_its_own_state(names: Names, programs: Programs) -> None:
    async def scenario(w: World) -> None:
        await w.tailnet.do("reserve", name="ht-taken")
        await w.tailnet.do("refuse", what="tag", on="true")
        taken = names.add(names.node("Taken", port=free_port()), "ht-taken")
        await w.becomes(taken, "tag_refused")
        assert await w.tailnet.labels() == []
        await w.tailnet.do("refuse", what="tag", on="false")
        taken = names.save(taken)
        found = await w.becomes(taken, "name_conflict")
        assert found.status.full_name == "ht-taken-1.fictional.ts.net"

        lost = names.add(names.node("Lost", port=free_port()), "ht-lost")
        first = (await w.becomes(lost, "published")).device_id
        await w.tailnet.do("remove", name="ht-lost")
        await w.becomes(lost, "removed")
        # BunnyUI does not bring back a device that a person removed, until a person asks.
        await asyncio.sleep(1)
        assert await w.tailnet.labels() == ["ht-taken-1"]
        lost = names.save(await asyncio.to_thread(w.found, lost))
        await w.becomes(lost, "published")
        assert (await asyncio.to_thread(w.found, lost)).device_id != first

        await w.tailnet.do("expire", name="ht-lost")
        await w.becomes(lost, "expired")
        # The name must not come back with a number, so the old device goes first.
        lost = names.save(await asyncio.to_thread(w.found, lost))
        found = await w.becomes(lost, "published")
        assert found.status.full_name == "ht-lost.fictional.ts.net"
        assert {call.split("/")[1] for call in await w.tailnet.do("calls")} <= {"tailnet", "device"}

    play(names, programs, scenario)


def test_a_state_that_moved_keeps_the_names_and_a_lost_state_waits(
    names: Names, programs: Programs
) -> None:
    async def scenario(w: World) -> None:
        item = names.add(names.node(port=free_port()), "ht-ridge")
        device = (await w.becomes(item, "published")).device_id
        with pytest.raises(RuntimeError, match="already running"):
            await w.command("pack")
        await w.stop()
        packed = await w.command("pack")
        with pytest.raises(RuntimeError, match="packed for a move"):
            await w.command("serve")
        w.state = w.sockets / "moved-state"
        await w.command("unpack", packed)
        await w.start()
        assert (await w.becomes(item, "published")).device_id == device

        await w.stop()
        w.state = w.sockets / "empty-state"
        await w.start()
        assert (await w.becomes(item, "removed")).status.code == "device_state_missing"
        assert len(await w.tailnet.made("POST")) == 1
        item = names.save(await asyncio.to_thread(w.found, item))
        assert (await w.becomes(item, "published")).device_id != device
        assert await w.tailnet.labels() == ["ht-ridge"]

    play(names, programs, scenario)
