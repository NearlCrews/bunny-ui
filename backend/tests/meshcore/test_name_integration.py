"""Fictional TCP radios exercise the MeshCore name through HTTP, the queue, and the collector."""

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSourceType
from bunnyui.domain.owner_management import OwnerQualification
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.source_providers import SourceCollectorContext
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.sources import PostgresSourceRepository

from backend.tests.direct.test_owner_integration import enroll, post, qualified, receipt
from backend.tests.direct.test_runtime import OBSERVATION_KEY, SOURCE, eventually, project
from backend.tests.history_api.support import Harness, open_harness
from backend.tests.meshcore.test_codec import LOCAL, PEER, contact, device_info, self_info

pytestmark = pytest.mark.integration
BOARD, FIRMWARE = "Synthetic board", "v1.19.0-0ec9083"


class NamedRadio:
    """One radio behind a TCP bridge. It remembers its name between connections."""

    def __init__(self, disconnect_after_write: bool = False) -> None:
        self.name = b"Base"
        self.disconnect_after_write = disconnect_after_write
        self.requests: list[bytes] = []
        self.connections = 0
        self.port = 0

    @asynccontextmanager
    async def listening(self) -> AsyncGenerator[None]:
        serve: Callable[[asyncio.StreamReader, asyncio.StreamWriter], Awaitable[None]]
        serve = self._connected
        server = await asyncio.start_server(serve, "127.0.0.1", 0)
        self.port = server.sockets[0].getsockname()[1]
        async with server:
            yield

    async def _connected(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        with suppress(asyncio.IncompleteReadError, ConnectionError):
            while await self.answer(reader, writer):
                await writer.drain()
        writer.close()

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        size = int.from_bytes((await reader.readexactly(3))[1:], "little")
        payload = await reader.readexactly(size)
        self.requests.append(payload[:1])
        replies: dict[int, tuple[bytes, ...]] = {
            0x16: (device_info(FIRMWARE.encode()),),
            # A reception can arrive between a request and its answer.
            0x01: (b"\x88\x14\xa5\x09\x00opaque", self_info(name=self.name)),
            0x04: (b"\x02" + bytes(4), b"\x04" + bytes(4)),
            0x08: (b"\x00",),
        }
        if payload[0] == 0x08:
            self.name = payload[1:]
            if self.disconnect_after_write:
                return False
        for body in replies[payload[0]]:
            writer.write(b">" + len(body).to_bytes(2, "little") + body)
        return True


class MeshCompanion(NamedRadio):
    """It knows one repeater, which answers it or stays quiet."""

    reachable = True

    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        size = int.from_bytes((await reader.readexactly(3))[1:], "little")
        payload = await reader.readexactly(size)
        self.requests.append(payload)
        peer, sent = bytes.fromhex(PEER), b"\x06\x00tag1" + bytes(4)
        replies: dict[int, tuple[bytes, ...]] = {
            0x16: (device_info(FIRMWARE.encode()),),
            0x01: (self_info(name=self.name),),
            0x04: (
                b"\x02" + (1).to_bytes(4, "little"),
                contact(name=b"Hilltop"),
                b"\x04" + bytes(4),
            ),
            0x1A: (sent, b"\x85\x00" + peer[:6] + bytes(4) + b"\x00\x02"),
            0x32: (sent, b"\x8c\x00tag1v1.19.0\nHilltop Two\nprivate note"),
        }
        for body in replies[payload[0]][: 1 if payload[0] == 0x1A and not self.reachable else None]:
            writer.write(b">" + len(body).to_bytes(2, "little") + body)
        return True


class NamedRepeater(NamedRadio):
    async def answer(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        query = (await reader.readuntil(b"\r"))[:-1]
        self.requests.append(query)
        values = {
            b"ver": FIRMWARE.encode() + b" (Build: 03-Dec-2026)",
            b"board": BOARD.encode(),
            b"get public.key": b"> " + LOCAL.encode(),
            b"get role": b"> repeater",
            b"get name": b"> " + self.name,
            b"get repeat": b"> on",
        }
        writer.write(query + b"\r\n  -> " + values.get(query, b'{"recv":1}') + b"\r\n")
        return True


@asynccontextmanager
async def managed(
    database: Database, directory: Path, radio: NamedRadio, source_type: MeshCoreSourceType
) -> AsyncGenerator[tuple[Harness, str, Callable[[], Any]]]:
    """Compose the application for one fictional MeshCore radio that is tested for names."""
    with database.session() as session:
        state = session.get_one(RuntimeState, 1)
        state.fixture_mode = state.transmissions_paused = False
    sources = SourceService(PostgresSourceRepository(database), None)
    network = sources.create_network("Fictional ridge", "fixture", "network", protocol="meshcore")
    settings = MeshCoreSettings(
        "Fictional bridge",
        network.id,
        source_type,
        "tcp",
        "127.0.0.1",
        LOCAL,
        port=radio.port,
        operation_timeout_seconds=2,
        handshake_timeout_seconds=15,
    )
    saved = sources.save_meshcore_source(settings, "fixture", "save", source_id=SOURCE)
    sources.save_meshcore_source(
        replace(settings, enabled=True),
        "fixture",
        "enable",
        source_id=SOURCE,
        revision=saved.revision,
    )
    role = "companion" if source_type == "companion" else "repeater"
    tested = OwnerQualification("tcp", BOARD, FIRMWARE, role)
    setting = "remote" if isinstance(radio, MeshCompanion) else "name"
    config = Config(
        database.engine.url,
        "fixture",
        fixture_mode=False,
        tested_radios={setting: {tested: None}},
    )
    services = compose(config, database)
    base = f"/nodes/meshcore:{network.id}:{PEER if setting == 'remote' else LOCAL}/management"
    if setting == "remote":
        base += "/settings/remote"

    @asynccontextmanager
    async def connected() -> AsyncGenerator[asyncio.Task[None]]:
        source = SourceRuntimeRepository(database).start_generation(SOURCE, 2)
        worker = services.source_providers.create_collector(
            SourceCollectorContext(
                config,
                database,
                source,
                HpkeSecretOpener(MappingPrivateKeys({})),
                ObservationSpool(directory, epoch=source.epoch),
                lambda: True,
                HmacObservationFingerprinter(OBSERVATION_KEY, "fixture"),
            )
        )
        assert isinstance(worker, MeshCoreCollector)
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run(stop, lambda: None))
        try:
            await eventually(lambda: qualified(database, harness, base))
            yield task
        finally:
            stop.set()
            await asyncio.wait_for(task, 8)

    with open_harness(database, owner_management_service=services.owner_management) as harness:
        yield harness, base, connected


async def read(harness: Harness, base: str) -> dict[str, Any]:
    path = base + "/settings/name/reads"
    return await receipt(harness, post(harness, path, {"source_id": SOURCE}, 202))


@pytest.mark.parametrize("lost", [False, True])
def test_a_companion_name_is_read_changed_and_read_back(
    database: Database, tmp_path: Path, lost: bool
) -> None:
    async def check() -> None:
        radio = NamedRadio(lost)
        async with (
            radio.listening(),
            managed(database, tmp_path, radio, "companion") as (harness, base, connected),
        ):
            async with connected() as first:
                started = list(radio.requests)
                assert b"\x08" not in started
                assert harness.read(base)["settings"][0]["setting"] == "name"
                enroll(harness, base, True)
                assert radio.requests == started
                seen = await read(harness, base)
                assert (seen["state"], seen["reading"]["value"]) == ("verified", "Base"), seen
                edit = {
                    "source_id": SOURCE,
                    "revision": seen["reading"]["revision"],
                    "value": "Hilltop \U0001f407",
                }
                path = base + "/settings/name"
                assert (
                    post(harness, path + "/previews", {**edit, "value": "A" * 32}, 422)["code"]
                    == "invalid_meshcore_name"
                )
                assert post(harness, path + "/previews", edit, 200)["after"] == edit["value"]
                saved = await receipt(harness, post(harness, path + "/changes", edit, 202))
                if lost:
                    assert (saved["state"], saved["reading"]) == ("unknown", None), saved
                    await asyncio.wait_for(asyncio.shield(first), 8)
                else:
                    assert saved["state"] == "verified", saved
                    assert saved["reading"]["value"] == edit["value"]
                    # A new probe follows at once, so every view gets the new name.
                    await eventually(lambda: shown(database) == edit["value"])
                    assert radio.connections == 1
            if lost:
                async with connected():
                    again = await read(harness, base)
                    assert again["reading"]["value"] == edit["value"]
            assert radio.requests.count(b"\x08") == 1
            assert radio.name.decode() == edit["value"]

    asyncio.run(check())


def shown(database: Database) -> str | None:
    project(database)
    with database.session() as session:
        return next((row.name for row in session.query(NodeProjection)), None)


def test_a_repeater_name_can_only_be_read(database: Database, tmp_path: Path) -> None:
    async def check() -> None:
        radio = NamedRepeater()
        async with (
            radio.listening(),
            managed(database, tmp_path, radio, "repeater_status") as (harness, base, connected),
            connected(),
        ):
            enroll(harness, base, True)
            seen = await read(harness, base)
            assert (seen["state"], seen["reading"]["value"]) == ("verified", "Base"), seen
            assert "only read this setting" in seen["reading"]["blocked"]
            edit = {
                "source_id": SOURCE,
                "revision": seen["reading"]["revision"],
                "value": "Hilltop",
            }
            path = base + "/settings/name"
            assert post(harness, path + "/changes", edit, 409)["code"] == "owner_setting_read_only"
            assert not any(query.startswith(b"set") for query in radio.requests)

    asyncio.run(check())


@pytest.mark.parametrize("reachable", [True, False])
def test_a_repeater_on_the_mesh_is_read_through_the_companion(
    database: Database, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reachable: bool
) -> None:
    monkeypatch.setattr("bunnyui.runtime.setting_driver.REMOTE_EXCHANGE_SECONDS", 1)

    async def check() -> None:
        radio = MeshCompanion()
        radio.reachable = reachable
        async with (
            radio.listening(),
            managed(database, tmp_path, radio, "companion") as (harness, base, connected),
            connected(),
        ):
            assert "without a password" in harness.read(base + "/enrollment")["note"]
            enroll(harness, base, True)
            assert not any(body[0] in (0x1A, 0x32) for body in radio.requests)
            job = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
            seen = await receipt(harness, job)
            if not reachable:
                assert (seen["state"], seen["code"]) == ("rejected", "owner_remote_silent")
                return
            assert (seen["state"], seen["reading"]["value"]) == ("verified", "Hilltop Two"), seen
            assert "private note" not in harness.get(base).text
            edit = {
                "source_id": SOURCE,
                "revision": seen["reading"]["revision"],
                "value": "Summit",
            }
            refused = post(harness, base + "/changes", edit, 409)
            assert refused["code"] == "owner_setting_read_only"

    asyncio.run(check())
