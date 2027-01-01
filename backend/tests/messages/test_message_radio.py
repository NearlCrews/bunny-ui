"""Messages between the web, an app, and one fake radio, with the real source and storage."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from threading import Event
from typing import Any

import pytest
from bunnyui.domain.sources import mesh_node_id
from bunnyui.services.messages import MessageService
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui_meshtastic.generated.meshtastic import mesh_pb2, portnums_pb2

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.direct.fake_gateway import PEER
from backend.tests.direct.test_runtime import SOURCE
from backend.tests.virtual_node.app_client import App, eventually
from backend.tests.virtual_node.rehearsal import KEYS, RehearsalRadio, project
from backend.tests.virtual_node.test_radio_sessions import Bench, bench

pytestmark = pytest.mark.integration


class Radio(RehearsalRadio):
    """Answers like the rehearsal, and can lose its connection while it takes a message."""

    def __init__(self) -> None:
        super().__init__()
        self.drops = False

    async def on_command(self, writer: asyncio.StreamWriter, packet: mesh_pb2.MeshPacket) -> None:
        if self.drops and packet.decoded.portnum == portnums_pb2.TEXT_MESSAGE_APP:
            self.packets.append(packet)
            await self.disappear()
            return
        await super().on_command(writer, packet)


@dataclass
class Web:
    api: OwnerApi
    b: Bench
    conversation: str = ""

    @asynccontextmanager
    async def source(self) -> AsyncGenerator[None]:
        """Run the source, and the projector once the start of the source no longer needs it."""
        async with self.b.source():
            stop = Event()
            projecting = asyncio.create_task(asyncio.to_thread(project, self.b.database, stop))
            try:
                yield
            finally:
                stop.set()
                await projecting

    async def call(self, method: str, path: str, value: Any = None) -> Any:
        # The radio answers on this event loop, so a request must not block it.
        response = await asyncio.to_thread(self.api.call, method, path, value)
        assert response.status_code < 300, response.text
        return response.json()

    async def open(self) -> None:
        (radio,) = (await self.call("GET", "/conversations"))["radios"]
        value = {"source_id": SOURCE, "node_id": mesh_node_id(radio["network_id"], PEER)}
        self.conversation = (await self.call("POST", "/conversations", value))["id"]

    async def send(self, text: str) -> str:
        epoch = PostgresCommandRepository(self.b.database).control().epoch
        value = {"source_id": SOURCE, "text": text, "epoch": epoch}
        path = f"/conversations/{self.conversation}/messages"
        return (await self.call("POST", path, value))["id"]

    async def messages(self) -> list[dict[str, Any]]:
        """Return the messages of the conversation, from oldest to newest."""
        page = await self.call("GET", f"/conversations/{self.conversation}/messages")
        return page["messages"][::-1]

    async def shows(
        self, predicate: Callable[[list[dict[str, Any]]], bool], timeout: float = 15
    ) -> list[dict[str, Any]]:
        async with asyncio.timeout(timeout):
            while not predicate(found := await self.messages()):
                await asyncio.sleep(0.1)
        return found

    async def reaches(self, text: str, state: str) -> None:
        await self.shows(
            lambda found: any(
                item["text"] == text and item["delivery"] and item["delivery"]["state"] == state
                for item in found
            )
        )


@asynccontextmanager
async def web(database: Database) -> AsyncGenerator[tuple[Web, Radio]]:
    async with bench(database, Radio) as b:
        service = MessageService(
            PostgresMessageRepository(database), PostgresCommandRepository(database)
        )
        with owner_client(database, message_service=service) as client:
            assert isinstance(b.radio, Radio)
            page = Web(OwnerApi(client), b)
            # The first run of the source makes the nodes of the radio known.
            async with page.source():
                await asyncio.sleep(1)
            await page.open()
            yield page, b.radio


def test_a_direct_message_leaves_once_and_only_its_target_delivers_it(
    database: Database,
) -> None:
    async def scenario() -> None:
        async with web(database) as (page, radio), page.source():
            await page.send("From the web")
            await page.reaches("From the web", "delivered")
            sent = radio.packets[0]
            assert (sent.to, sent.pki_encrypted, sent.public_key) == (PEER, True, KEYS[PEER])
            # The answer of the fictional node arrives with public-key encryption.
            found = await page.shows(lambda items: len(items) == 2)
            assert [(item["text"], item["outgoing"], item["verified"]) for item in found] == [
                ("From the web", True, False),
                ("Heard 12 bytes", False, True),
            ]
            radio.answering = False
            await page.send("Into silence")
            await page.reaches("Into silence", "dispatched")
            await asyncio.sleep(1)
            assert (await page.messages())[-1]["delivery"]["state"] == "dispatched"
            assert radio.sent_texts() == ["From the web", "Into silence"]

    asyncio.run(scenario())


def test_a_message_of_an_app_and_of_the_radio_are_one_message(database: Database) -> None:
    async def scenario() -> None:
        async with web(database) as (page, radio), page.source(), App(page.b.port) as app:
            await app.handshake()
            await app.text("From an app", 4001, to=PEER)
            await page.reaches("From an app", "delivered")
            echo = radio.live_packet(portnums_pb2.TEXT_MESSAGE_APP, b"From an app", 4001)
            echo.packet.CopyFrom(radio.packets[0])
            await radio.send(echo)
            # The copy of the radio joins the message of the app, and adds no second one.
            found = await page.shows(lambda items: len(items) == 2 and bool(items[0]["receptions"]))
            await asyncio.sleep(1)
            assert await page.messages() == found
            assert [item["origin"] for item in found] == ["app", "radio"]
            # The app sees what a person writes in the browser.
            await page.send("From the web")
            async with asyncio.timeout(15):
                while "From the web" not in app.texts():
                    await asyncio.sleep(0.1)

    asyncio.run(scenario())


def test_a_waiting_message_survives_a_restart_and_leaves_once(database: Database) -> None:
    async def scenario() -> None:
        async with web(database) as (page, radio):
            async with page.source():
                # Without ownership, the source takes no message from the queue.
                page.b.owned[0] = False
                await page.send("Through a restart")
                await asyncio.sleep(1)
                assert radio.sent_texts() == []
                await page.reaches("Through a restart", "waiting")
            page.b.owned[0] = True
            async with page.source():
                await page.reaches("Through a restart", "delivered")
            async with page.source():
                await asyncio.sleep(1)
                assert radio.sent_texts() == ["Through a restart"]

    asyncio.run(scenario())


def test_a_message_that_was_leaving_when_the_radio_vanished_stays_unknown(
    database: Database,
) -> None:
    async def scenario() -> None:
        async with web(database) as (page, radio):
            async with page.source():
                radio.drops = True
                await page.send("Half sent")
                async with asyncio.timeout(15):
                    while not radio.sent_texts():
                        await asyncio.sleep(0.05)
            radio.drops = False
            await radio.listen()
            async with page.source():
                await page.reaches("Half sent", "unknown")
                await page.send("Afterward")
                await page.reaches("Afterward", "delivered")
                assert radio.sent_texts() == ["Half sent", "Afterward"]
                assert (await page.messages())[0]["delivery"]["state"] == "unknown"

    asyncio.run(scenario())


@pytest.mark.parametrize("scope", ["message", "conversation", "all"])
def test_reconnect_does_not_replay_deleted_text(database: Database, scope: str) -> None:
    async def scenario() -> None:
        async with web(database) as (page, radio), page.source():
            radio.answering = False
            message_id = await page.send("Forget this")
            await page.reaches("Forget this", "dispatched")
            async with App(page.b.port) as before:
                await before.handshake()
                await eventually(lambda: "Forget this" in before.texts())
            path = {
                "message": f"/messages/{message_id}/text",
                "conversation": f"/conversations/{page.conversation}/text",
                "all": "/message-text",
            }[scope]
            deleted = await asyncio.to_thread(page.api.call, "DELETE", path)
            assert deleted.is_success
            async with App(page.b.port) as after:
                await after.handshake()
                await radio.say("Still live", 9123)
                await eventually(lambda: "Still live" in after.texts())
                assert "Forget this" not in after.texts()

    asyncio.run(scenario())
