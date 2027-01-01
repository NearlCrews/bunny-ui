"""The whole path of the page: database, keeper, publisher program, tailnet, and app."""

import asyncio
import json
import ssl
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.request import urlopen
from uuid import uuid4

import pytest
import uvicorn
from bunnyui.api.app import create_app
from bunnyui.domain.auth import digest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.web_name import Step, WebName, describe
from bunnyui.runtime.web_listeners import web_path
from bunnyui.security.passwords import Argon2Passwords
from bunnyui.services.auth import AuthService
from bunnyui.services.observations import ObservationService
from bunnyui.services.plugins import PluginLoader
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.web_name import PostgresWebNameRepository

from backend.tests.commands.test_command_repository import bench
from backend.tests.publications.conftest import Names, names
from backend.tests.publications.test_publisher import SECONDS, Programs, World, play, programs

__all__ = ["bench", "names", "programs"]
pytestmark = pytest.mark.integration
ACTOR = "session:fictional-owner"
FULL = "bunnyui.fictional.ts.net"
LOCAL = "http://127.0.0.1:4180"


@asynccontextmanager
async def page(w: World) -> AsyncGenerator[None]:
    """Run the real app on the private socket only."""
    database = w.names.bench.database
    path = web_path(w.sockets)
    app = create_app(
        AuthService(PostgresAuthRepository(database), Argon2Passwords(), digest("setup")),
        ObservationService(PostgresObservationRepository(database)),
        PluginLoader({}),
        public_origin=LOCAL,
        allow_insecure_http=True,
        web_socket=path,
    )
    server = uvicorn.Server(
        uvicorn.Config(app, uds=str(path), log_config=None, proxy_headers=False, lifespan="off")
    )
    serving = asyncio.create_task(server.serve())
    try:
        yield
    finally:
        server.should_exit = True
        await serving


async def ask(w: World, method: str, path: str, value: Any = None, origin: str = "") -> Any:
    """Send one request from a phone, and return its status, headers, and text."""
    door = await w.tailnet.do("dial", phone="phone", name="bunnyui", port="443")
    authority = await asyncio.to_thread(
        lambda: urlopen(f"{w.tailnet.url}/simulator/authority", timeout=SECONDS).read().decode()
    )
    reader, writer = await asyncio.open_connection(
        "127.0.0.1",
        door["port"],
        ssl=ssl.create_default_context(cadata=authority),
        server_hostname=FULL,
    )
    body = json.dumps(value).encode() if value is not None else b""
    lines = [
        f"{method} {path} HTTP/1.1",
        f"Host: {FULL}",
        "X-Forwarded-For: 100.64.9.9",
        "Connection: close",
        f"Content-Length: {len(body)}",
        "Content-Type: application/json",
        *([f"Origin: {origin}"] if origin else []),
    ]
    writer.write("\r\n".join(lines).encode() + b"\r\n\r\n" + body)
    async with asyncio.timeout(SECONDS):
        head, _, text = (await reader.read()).decode().partition("\r\n\r\n")
    writer.close()
    return int(head.split(" ")[1]), head.lower(), text


def test_a_person_approves_the_page_and_signs_in_from_a_phone(
    names: Names, programs: Programs
) -> None:
    async def scenario(w: World) -> None:
        repository = PostgresWebNameRepository(names.bench.database)

        async def becomes(step: Step, field: str | None = None) -> WebName:
            shown: WebName | None = None
            try:
                async with asyncio.timeout(SECONDS):
                    while True:
                        stored = await asyncio.to_thread(repository.web_name)
                        shown = describe(stored, utc_now(), None)
                        if shown.step is step and (field is None or getattr(shown, field)):
                            return shown
                        await asyncio.sleep(0.05)
            except TimeoutError:
                raise AssertionError((step, shown, w.log.read_text())) from None

        async with page(w):
            await asyncio.to_thread(repository.save, 0, "bunnyui", True, ACTOR, uuid4().hex)
            link = (await becomes(Step.APPROVE, "sign_in_url")).sign_in_url
            assert link is not None
            await w.tailnet.do("approve", link=link)
            ready = await becomes(Step.READY)
            assert ready.address == f"https://{FULL}" and ready.expires_at is not None

            assert (await ask(w, "GET", "/healthz"))[0] == 200
            owner = {"setup_token": "setup", "username": "owner", "password": "a-long-passphrase"}
            refused = await ask(w, "POST", "/api/v1/setup", owner, LOCAL)
            assert refused[0] == 403 and "origin_denied" in refused[2]
            status, head, _ = await ask(w, "POST", "/api/v1/setup", owner, f"https://{FULL}")
            assert status == 200 and "; secure" in head and "samesite=strict" in head

        assert (await ask(w, "GET", "/healthz"))[0] == 502
        assert (await becomes(Step.WAIT)).message is not None
        await asyncio.to_thread(repository.remove, 1, ACTOR, uuid4().hex)
        assert (await becomes(Step.NEW)).revision == 0
        assert not (Path(w.state) / "names" / "web").exists()
        # The stored token must not delete a device that belongs to a person.
        assert await w.tailnet.made("DELETE") == [] and await w.tailnet.made("POST") == []
        assert link not in w.log.read_text()

    play(names, programs, scenario)
