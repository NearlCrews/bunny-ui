"""Every test of the app sessions again, with each app connected through a published name."""

import inspect
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest
from bunnyui.domain.virtual_nodes import VirtualNode
from bunnyui.ports.virtual_nodes import ReplayPacket, SessionName, SessionPlan, SessionSource
from bunnyui.runtime.publication_header import PUBLICATION_TLV
from bunnyui.runtime.virtual_node_link import apps_path

from backend.tests.virtual_node import test_session_service as sessions

from .test_publication_header import header, value
from .test_published_sessions import PHONE, PublishedApp

# These are about the ordinary ports themselves.
PORTS_ONLY = {"test_networks_open_only_when_chosen_and_configured"}
TESTS: dict[str, Callable[..., object]] = {
    name: test
    for name, test in vars(sessions).items()
    if name.startswith("test_") and callable(test) and name not in PORTS_ONLY
}


class NamedBench(sessions.Bench):
    """Every endpoint also has a name, which carries its port so that a test can find it."""

    async def use(
        self,
        *nodes: VirtualNode,
        epoch: str = "epoch-one",
        deleted: frozenset[ReplayPacket] = frozenset(),
        sources: tuple[SessionSource, ...] | None = None,
    ) -> None:
        names = tuple(SessionName(f"name-{item.settings.port}", item.id, True) for item in nodes)
        await self.server.apply(SessionPlan(epoch, nodes, names, deleted, sources=sources))


@pytest.mark.parametrize("name", TESTS)
def test_through_a_name(
    name: str, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> None:
    connected: list[int] = []
    ordinary = sessions.bench

    @asynccontextmanager
    async def bench(**options: Any) -> AsyncGenerator[sessions.Bench]:
        with TemporaryDirectory(prefix="bunny-") as directory:
            path = apps_path(Path(directory))

            def app(port: int) -> PublishedApp:
                connected.append(port)
                return PublishedApp(
                    path, header(PHONE, value(PUBLICATION_TLV, f"name-{port}".encode()))
                )

            monkeypatch.setattr(sessions, "App", app)
            async with ordinary(published=path, **options) as subject:
                yield NamedBench(subject.server, subject.source, subject.path)

    monkeypatch.setattr(sessions, "bench", bench)
    test = TESTS[name]
    test(**{item: request.getfixturevalue(item) for item in inspect.signature(test).parameters})
    assert connected or "App(" not in inspect.getsource(test)
