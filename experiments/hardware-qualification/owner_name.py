"""Qualify the local name workflow on one physical Meshtastic radio over USB.

The run renames the radio through the same HTTP API, command queue, and collector as an
installation, restores its name, and compares its settings with a private baseline. It needs an
owned test database. See README.md in this directory before you run it.
"""

import argparse
import asyncio
import contextlib
import json
import os
import subprocess
import sys
import time
from collections.abc import AsyncGenerator, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / path)
    for path in (
        ".",
        "backend/src",
        "plugins/meshtastic",
        "plugins/meshtastic_mqtt",
        "plugins/meshtastic_direct",
        "plugins/radio_io",
        "plugins/meshcore",
        "plugins/fixture",
        # The test support imports its neighbors by their short names.
        "backend/tests",
    )
]

from bunnyui.domain.direct_sources import DirectSettings  # noqa: E402
from bunnyui.domain.owner_management import OwnerQualification  # noqa: E402
from bunnyui.domain.sources import mesh_node_id  # noqa: E402
from bunnyui.runtime.composition import compose  # noqa: E402
from bunnyui.runtime.config import Config  # noqa: E402
from bunnyui.runtime.direct_source import DirectCollector  # noqa: E402
from bunnyui.runtime.source_providers import SourceCollectorContext  # noqa: E402
from bunnyui.runtime.spool import ObservationSpool  # noqa: E402
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter  # noqa: E402
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys  # noqa: E402
from bunnyui.services.sources import SourceService  # noqa: E402
from bunnyui.storage.database import Database  # noqa: E402
from bunnyui.storage.models import RuntimeState  # noqa: E402
from bunnyui.storage.source_runtime import SourceRuntimeRepository  # noqa: E402
from bunnyui.storage.sources import PostgresSourceRepository  # noqa: E402
from bunnyui_meshtastic.generated.meshtastic import (  # noqa: E402
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic.identify import ONLY_CONFIGURATION, IdentityReader  # noqa: E402
from bunnyui_meshtastic.local_owner import LocalOwnerExchange, OwnerResult  # noqa: E402
from bunnyui_meshtastic_direct.transport import RadioLink, RadioTransportError, open_link  # noqa: E402

from backend.tests.conftest import isolated_database  # noqa: E402
from backend.tests.direct.test_owner_integration import enroll, post, receipt  # noqa: E402
from backend.tests.direct.test_runtime import OBSERVATION_KEY, eventually, project, running  # noqa: E402
from backend.tests.history_api.support import Harness, open_harness  # noqa: E402

SOURCE = "qualification-source"
UNKNOWN_NODE = "!00000001"
# Firmware schedules a restart after it stores a name. USB disappears and comes back.
RESTART_SECONDS = 40


@dataclass
class Radio:
    """What one direct reading found. Raw settings can hold keys, so they stay private."""

    node: int = 0
    firmware: str = ""
    board: int = 0
    role: int | None = None
    owner: mesh_pb2.User = field(default_factory=mesh_pb2.User)
    public_key: bytes = b""
    settings: dict[str, bytes] = field(default_factory=dict[str, bytes])

    @property
    def id(self) -> str:
        return f"!{self.node:08x}"


def settings_for(port: str, node: str = UNKNOWN_NODE) -> DirectSettings:
    return DirectSettings("Qualification radio", "local", "serial", port, node)


async def wait_for_port(port: str) -> None:
    async with asyncio.timeout(RESTART_SECONDS):
        while not Path(port).exists():
            await asyncio.sleep(0.25)


@asynccontextmanager
async def direct(port: str) -> AsyncGenerator[RadioLink]:
    """Open the port once a restarting radio offers it again."""
    deadline = time.monotonic() + RESTART_SECONDS
    while True:
        await wait_for_port(port)
        try:
            async with open_link(replace(settings_for(port), operation_timeout_seconds=5)) as link:
                yield link
                with contextlib.suppress(RadioTransportError):
                    await link.write(IdentityReader.goodbye())
                return
        except RadioTransportError as error:
            if error.code not in {"connect_failed", "connect_timeout"}:
                raise
            if time.monotonic() >= deadline:
                raise
            await asyncio.sleep(1)


async def exchange(link: RadioLink, radio: Radio, op: LocalOwnerExchange) -> OwnerResult:
    await link.write(op.start())
    async with asyncio.timeout(20):
        while op.result is None:
            message = mesh_pb2.FromRadio.FromString(await link.read())
            decoded = message.packet.decoded
            if decoded.portnum == portnums_pb2.ADMIN_APP and decoded.request_id == op.pending_id:
                admin = admin_pb2.AdminMessage.FromString(decoded.payload)
                if admin.HasField("get_owner_response"):
                    radio.owner.CopyFrom(admin.get_owner_response)
            for body in op.receive(message):
                await link.write(body)
    return op.result


async def inspect(link: RadioLink) -> Radio:
    """Read the radio's own settings and owner record. Nothing goes over the mesh."""
    radio = Radio()
    await link.write(IdentityReader.request())
    async with asyncio.timeout(60):
        while True:
            try:
                message = mesh_pb2.FromRadio.FromString(await link.read())
            except RadioTransportError as error:
                # A radio that is still starting can miss the first request.
                if error.code != "read_timeout" or radio.node:
                    raise
                await link.write(IdentityReader.request())
                continue
            variant = message.WhichOneof("payload_variant")
            if variant == "my_info":
                radio.node = message.my_info.my_node_num
            elif variant == "metadata":
                radio.firmware = message.metadata.firmware_version
                radio.board = message.metadata.hw_model
            elif variant == "node_info" and message.node_info.num == radio.node:
                radio.public_key = message.node_info.user.public_key
            elif variant in {"config", "moduleConfig", "channel", "deviceuiConfig"}:
                value = getattr(message, variant)
                part = (
                    str(value.index)
                    if variant == "channel"
                    else value.WhichOneof("payload_variant")
                    if variant != "deviceuiConfig"
                    else ""
                )
                radio.settings[f"{variant}.{part}"] = value.SerializeToString(deterministic=True)
                if variant == "config" and part == "device":
                    radio.role = value.device.role
            elif message.config_complete_id == ONLY_CONFIGURATION:
                break
    result = await exchange(
        link,
        radio,
        LocalOwnerExchange(
            radio.node,
            "read",
            revision_key=os.urandom(32),
            local_public_key=radio.public_key or None,
        ),
    )
    if result.state != "read":
        raise SystemExit(f"The owner record could not be read: {result.code}")
    return radio


def save_private(directory: Path, name: str, radio: Radio) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = directory / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-{name}.json"
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "w") as stream:
        json.dump(
            {
                "node": radio.id,
                "owner": radio.owner.SerializeToString(deterministic=True).hex(),
                "settings": {key: value.hex() for key, value in radio.settings.items()},
            },
            stream,
        )


@contextmanager
def paused(container: str | None) -> Generator[None]:
    """Give this run the only connection, and always hand the port back."""
    if container is None:
        yield
        return
    try:
        subprocess.run(["docker", "stop", container], check=True, stdout=subprocess.DEVNULL)
        yield
    finally:
        subprocess.run(["docker", "start", container], check=True, stdout=subprocess.DEVNULL)


class Workflow:
    """The installed services against a disposable database, and one physical radio."""

    def __init__(self, database: Database, port: str, radio: Radio, directory: Path) -> None:
        assert radio.role is not None
        self.database, self.directory = database, directory
        self.config = Config(
            database.engine.url,
            "fixture",
            fixture_mode=False,
            owner_qualifications=frozenset(
                {OwnerQualification("serial", radio.board, radio.firmware, radio.role)}
            ),
            serial_devices=(port,),
        )
        self.services = compose(self.config, database)
        with database.session() as session:
            state = session.get_one(RuntimeState, 1)
            state.fixture_mode = state.transmissions_paused = False
        sources = SourceService(PostgresSourceRepository(database), None)
        network = sources.create_network("Qualification mesh", "fixture", "network")
        settings = replace(settings_for(port, radio.id), network_id=network.id)
        saved = sources.save_direct_source(settings, "fixture", "save", source_id=SOURCE)
        sources.save_direct_source(
            replace(settings, enabled=True),
            "fixture",
            "enable",
            source_id=SOURCE,
            revision=saved.revision,
        )
        self.port = port
        self.runtime = SourceRuntimeRepository(database)
        self.target = mesh_node_id(network.id, radio.node)
        self.base = f"/nodes/{self.target}/management"

    async def rename(self, harness: Harness, before: str, after: str) -> dict[str, float]:
        """Read, preview, apply, and confirm one name on a new connection."""
        await wait_for_port(self.port)
        source = self.runtime.start_generation(SOURCE, 2)
        collector = self.services.source_providers.create_collector(
            SourceCollectorContext(
                self.config,
                self.database,
                source,
                HpkeSecretOpener(MappingPrivateKeys({})),
                ObservationSpool(self.directory, epoch=source.epoch),
                lambda: True,
                HmacObservationFingerprinter(OBSERVATION_KEY, "fixture"),
            )
        )
        assert isinstance(collector, DirectCollector)
        started = time.monotonic()
        async with running(collector) as task:

            def ready() -> bool:
                project(self.database)
                reply = harness.get(self.base + "/enrollment")
                return (
                    reply.status_code == 200
                    and reply.json()["qualified"]
                    and reply.json()["reason"] is None
                )

            await eventually(ready, 75)
            connected = time.monotonic()
            if not harness.read(self.base + "/enrollment")["enrolled"]:
                enroll(harness, self.base, True)
            read = await receipt(
                harness, post(harness, self.base + "/reads", {"source_id": SOURCE}, 202)
            )
            assert read["state"] == "verified", (read["state"], read["code"])
            assert read["snapshot"]["long_name"] == before, "The radio reports another name"
            assert read["snapshot"]["rename_blocked_reason"] is None, "This owner is read-only"
            edit = {
                "source_id": SOURCE,
                "revision": read["snapshot"]["revision"],
                "long_name": after,
            }
            preview = post(harness, self.base + "/previews", edit, 200)
            assert (preview["before"], preview["after"]) == (before, after)
            applying = time.monotonic()
            saved = await receipt(harness, post(harness, self.base + "/changes", edit, 202))
            assert saved["state"] == "verified", (saved["state"], saved["code"])
            assert saved["snapshot"]["long_name"] == after
            confirmed = time.monotonic()
            # Leave the radio alone until its restart ends this connection.
            await asyncio.wait({task}, timeout=20)
            return {
                "connect_seconds": round(connected - started, 1),
                "confirm_seconds": round(confirmed - applying, 1),
                "restarted_after_seconds": round(time.monotonic() - confirmed, 1)
                if task.done()
                else -1,
            }


async def put_back(port: str, original: Radio) -> bool:
    """Restore the saved name directly if the workflow could not. Return whether it had to."""
    for remaining in (2, 1, 0):
        try:
            return await _put_back(port, original)
        except RadioTransportError, TimeoutError:
            if not remaining:
                raise
            await asyncio.sleep(5)
    raise AssertionError("unreachable")


async def _put_back(port: str, original: Radio) -> bool:
    async with direct(port) as link:
        now = await inspect(link)
        if now.node != original.node:
            raise SystemExit("Another radio answered on this port. Nothing was written.")
        if now.owner.long_name == original.owner.long_name:
            return False
        key = os.urandom(32)

        def op(action: str, revision: str | None = None) -> LocalOwnerExchange:
            return LocalOwnerExchange(
                original.node,
                "rename" if action == "rename" else "read",
                revision_key=key,
                local_public_key=original.public_key or None,
                expected_revision=revision,
                long_name=original.owner.long_name if action == "rename" else None,
            )

        read = await exchange(link, now, op("read"))
        result = await exchange(link, now, op("rename", read.revision))
        if result.state != "verified":
            raise SystemExit("RESTORE FAILED. Set the original name in the Meshtastic app.")
    return True


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    async with direct(args.port) as link:
        before = await inspect(link)
    save_private(args.private_dir, "before", before)
    name = before.owner.long_name
    if name != args.expect_name:
        raise SystemExit("This radio has another name than --expect-name. Nothing was written.")
    if before.role is None:
        raise SystemExit("The radio did not report its device role. Nothing was written.")
    report: dict[str, object] = {
        "transport": "serial",
        "board": mesh_pb2.HardwareModel.Name(before.board),
        "board_number": before.board,
        "firmware": before.firmware,
        "role": config_pb2.Config.DeviceConfig.Role.Name(before.role),
        "role_number": before.role,
        "canonical_owner_id": before.owner.id == before.id,
    }
    if args.read_only or not report["canonical_owner_id"]:
        return {**report, "result": "read only"}
    try:
        workflow = Workflow(database, args.port, before, directory)
        with open_harness(
            database, owner_management_service=workflow.services.owner_management
        ) as harness:
            report["rename"] = await workflow.rename(harness, name, args.temporary_name)
            report["restore"] = await workflow.rename(harness, args.temporary_name, name)
    finally:
        await asyncio.sleep(1)
        report["restored_directly"] = await put_back(args.port, before)
    async with direct(args.port) as link:
        after = await inspect(link)
    save_private(args.private_dir, "after", after)
    report["owner_identical"] = after.owner == before.owner
    report["settings_compared"] = len(before.settings)
    report["settings_changed"] = sorted(
        key
        for key in before.settings.keys() | after.settings.keys()
        if before.settings.get(key) != after.settings.get(key)
    )
    passed = report["owner_identical"] and not report["settings_changed"]
    report["result"] = "passed" if passed and not report["restored_directly"] else "failed"
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, help="The radio's /dev/serial/by-id/ path")
    parser.add_argument("--expect-name", required=True, help="The long name it must report")
    parser.add_argument("--temporary-name", default="BunnyUI name test")
    parser.add_argument("--private-dir", required=True, type=Path)
    parser.add_argument("--pause-container", help="A container to stop for the length of the run")
    parser.add_argument("--read-only", action="store_true", help="Stop after the baseline")
    args = parser.parse_args()
    if not args.port.startswith("/dev/serial/by-id/"):
        parser.error("--port must name one radio by its USB serial number")
    with (
        isolated_database(os.environ["BUNNY_UI_TEST_DATABASE_CONFIG"]) as database,
        TemporaryDirectory() as directory,
        paused(args.pause_container),
    ):
        print(json.dumps(asyncio.run(qualify(args, database, Path(directory))), indent=2))


if __name__ == "__main__":
    main()
