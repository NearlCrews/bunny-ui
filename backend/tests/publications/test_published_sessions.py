"""Apps that reach the session service through the publisher's private socket."""

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Self

import pytest
from bunnyui.domain.virtual_nodes import VirtualNode
from bunnyui.ports.virtual_nodes import SessionName, SessionPlan
from bunnyui.runtime.publication_header import PUBLICATION_TLV
from bunnyui.runtime.virtual_node_link import apps_path

from backend.tests.virtual_node.app_client import App, eventually
from backend.tests.virtual_node.test_session_service import Bench, bench, free_port, node, text

from .test_publication_header import NAME, header, value

PHONE = "100.64.0.7"
ONE = SessionName("publication-one", "one", True)
TWO = SessionName("publication-two", "two", True)


class PublishedApp(App):
    """The same app, whose connection the publisher passes on."""

    def __init__(self, path: Path, start: bytes) -> None:
        super().__init__(0)
        self.path, self.start = path, start

    async def __aenter__(self) -> Self:
        reader, self.writer = await asyncio.open_unix_connection(str(self.path))
        self.writer.write(self.start)
        self._reading = asyncio.create_task(self._read(reader))
        return self


@asynccontextmanager
async def published() -> AsyncGenerator[tuple[Bench, Path]]:
    with TemporaryDirectory(prefix="bunny-") as directory:
        path = apps_path(Path(directory))
        async with bench(published=path) as b:
            assert path.stat().st_mode & 0o777 == 0o600
            yield b, path
        assert not path.exists()


async def use(b: Bench, *names: SessionName, nodes: tuple[VirtualNode, ...] | None = None) -> None:
    nodes = (node(4403),) if nodes is None else nodes
    await b.server.apply(SessionPlan("epoch-one", nodes, names))


async def begin(b: Bench, port: int, *names: SessionName) -> None:
    await b.start(node(port))
    await use(b, *names, nodes=(node(port),))


def test_an_app_through_a_name_is_an_ordinary_app_with_its_own_address() -> None:
    async def scenario() -> None:
        async with published() as (b, path):
            port = free_port()
            await begin(b, port, ONE)
            assert b.server.ports()[ONE.id].last_app_at is None
            async with PublishedApp(path, header(PHONE, NAME)) as phone, App(port) as local:
                await phone.handshake()
                await local.handshake()
                await b.source.radio(text("from the mesh", 72))
                await eventually(lambda: "from the mesh" in phone.texts())
                sessions = b.server.statuses()["one"].sessions
                assert {item.address for item in sessions} == {PHONE, "127.0.0.1"}
                report = b.server.ports()[ONE.id]
                assert report.accepting and report.sessions == 1
                assert report.last_app_at is not None

    asyncio.run(scenario())


def test_a_connection_without_a_known_name_reaches_nothing() -> None:
    async def scenario() -> None:
        async with published() as (b, path):
            await begin(b, free_port())
            for start in (header(PHONE, NAME), b"\x94\xc3\x00\x02\x18\x01" * 4):
                async with PublishedApp(path, start) as app:
                    await eventually(lambda app=app: app.closed)
                    assert app.received == []

    asyncio.run(scenario())


def test_the_header_on_an_ordinary_port_is_not_believed() -> None:
    async def scenario() -> None:
        async with published() as (b, _path):
            port = free_port()
            await begin(b, port, ONE)
            async with App(port) as app:
                app.writer.write(header("192.0.2.66", NAME))
                await app.handshake()
                (session,) = b.server.statuses()["one"].sessions
                assert session.address == "127.0.0.1"
                assert b.server.ports()[ONE.id].last_app_at is None

    asyncio.run(scenario())


def test_a_name_that_leaves_keeps_its_app_and_accepts_no_other() -> None:
    async def scenario() -> None:
        async with published() as (b, path):
            port = free_port()
            await begin(b, port, ONE)
            async with PublishedApp(path, header(PHONE, NAME)) as app:
                await app.handshake()
                await use(b, SessionName(ONE.id, "one", False), nodes=(node(port),))
                report = b.server.ports()[ONE.id]
                assert (report.accepting, report.sessions) == (False, 1)
                async with PublishedApp(path, header(PHONE, NAME)) as late:
                    await eventually(lambda: late.closed)
                await b.source.radio(text("still here", 73))
                await eventually(lambda: "still here" in app.texts())

    asyncio.run(scenario())


def test_an_old_name_never_leads_to_another_radio_during_a_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opening, opened, start_server = asyncio.Event(), asyncio.Event(), asyncio.start_server

    async def held(*values: Any, **named: Any) -> asyncio.Server:
        opening.set()
        await opened.wait()
        return await start_server(*values, **named)

    async def scenario() -> None:
        async with published() as (b, path):
            one, two = node(free_port()), node(free_port(), "two")
            await b.start(one, two)
            await use(b, ONE, TWO, nodes=(one, two))
            monkeypatch.setattr(asyncio, "start_server", held)
            other = node(one.settings.port, source_id="another-radio")
            change = asyncio.create_task(use(b, TWO, nodes=(other, two)))
            await asyncio.wait_for(opening.wait(), 5)
            async with PublishedApp(path, header(PHONE, NAME)) as app:
                await eventually(lambda: app.closed)
                assert app.received == []
            assert ONE.id not in b.server.ports()
            # The change does not concern this name.
            start = header(PHONE, value(PUBLICATION_TLV, TWO.id.encode()))
            async with PublishedApp(path, start) as app:
                await app.handshake()
            opened.set()
            await change

    asyncio.run(scenario())


def test_the_limit_of_a_virtual_node_counts_every_way_in() -> None:
    async def scenario() -> None:
        async with published() as (b, path):
            port = free_port()
            limited = node(port, max_sessions=1)
            await b.start(limited)
            await use(b, ONE, nodes=(limited,))
            async with App(port) as local:
                await local.handshake()
                async with PublishedApp(path, header(PHONE, NAME)) as app:
                    await eventually(lambda: app.closed)
                (refusal,) = b.server.statuses()["one"].refusals
                assert refusal.kind == "too_many_sessions"

    asyncio.run(scenario())
