"""What the checks of this directory share: one physical radio on USB, and the installed services.

The checks use the same HTTP API, command queue, and collector as an installation. They compare
the radio's settings with a private baseline. They need an owned test database.
"""

import argparse
import asyncio
import contextlib
import json
import os
import subprocess
import time
from collections.abc import AsyncGenerator, Callable, Coroutine, Generator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.owner_management import (
    RESTARTING_SETTINGS,
    OwnerQualification,
    RadioSetting,
)
from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui.domain.sources import mesh_node_id
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import Config
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.source_providers import SourceCollectorContext
from bunnyui.runtime.spool import ObservationSpool
from bunnyui.security.observation_fingerprints import HmacObservationFingerprinter
from bunnyui.security.secrets import HpkeSecretOpener, MappingPrivateKeys
from bunnyui.services.sources import SourceService
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic.identify import ONLY_CONFIGURATION, IdentityReader
from bunnyui_meshtastic.local_exchange import LocalExchange
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from bunnyui_meshtastic.local_section import LocalSectionExchange
from bunnyui_meshtastic_direct.transport import RadioLink, RadioTransportError, open_link

from backend.tests.conftest import isolated_database
from backend.tests.direct.test_owner_integration import enroll, post, receipt
from backend.tests.direct.test_runtime import OBSERVATION_KEY, eventually, project, running
from backend.tests.history_api.support import ORIGIN, Harness, open_harness

__all__ = ["ORIGIN", "Harness", "open_harness", "post", "receipt"]

SOURCE = "qualification-source"
UNKNOWN_NODE = "!00000001"
# Firmware schedules a restart after it stores a setting. USB disappears and comes back.
RESTART_SECONDS = 40
# What the tested client builds use for a display timeout of zero.
DEFAULT_SECONDS = 600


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


async def exchange(link: RadioLink, radio: Radio, op: LocalExchange) -> ExchangeResult:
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
        tested = OwnerQualification("serial", radio.board, radio.firmware, radio.role)
        self.database, self.directory = database, directory
        self.config = Config(
            database.engine.url,
            "fixture",
            fixture_mode=False,
            tested_radios={
                "name": {tested: None},
                "display": {tested: DEFAULT_SECONDS},
                "preset": {tested: None},
                "restart": {tested: None},
            },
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

    @asynccontextmanager
    async def connected(self, harness: Harness, base: str) -> AsyncGenerator[asyncio.Task[None]]:
        """Open one new collector connection that may use the setting at this path."""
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
        async with running(collector) as task:

            def ready() -> bool:
                project(self.database)
                reply = harness.get(base + "/enrollment")
                return (
                    reply.status_code == 200
                    and reply.json()["qualified"]
                    and reply.json()["reason"] is None
                )

            await eventually(ready, 75)
            if not harness.read(base + "/enrollment")["enrolled"]:
                enroll(harness, base, True)
            yield task


async def settled(harness: Harness, path: str, states: set[str]) -> dict[str, Any]:
    """Wait until the receipt leaves these states, within the request limit of the API."""
    deadline = time.monotonic() + 60
    while (receipt := harness.read(path))["state"] in states:
        assert time.monotonic() < deadline, f"The change is still {receipt['state']}"
        await asyncio.sleep(1)
    return receipt


async def change(
    workflow: Workflow,
    harness: Harness,
    setting: RadioSetting,
    before: int | None,
    after: int | None,
) -> dict[str, float]:
    """Read, preview, apply, and confirm one setting. A restart counts from the read itself."""
    base = f"{workflow.base}/settings/{setting}"
    async with workflow.connected(harness, base) as task:
        read = await receipt(harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202))
        assert read["state"] == "verified", (read["state"], read["code"])
        saved_value = read["reading"]["value"]
        assert read["reading"]["blocked"] is None, read["reading"]["blocked"]
        assert before is None or saved_value == before, "The radio reports another value"
        wanted = saved_value + 1 if after is None else after
        edit = {
            "source_id": SOURCE,
            "revision": read["reading"]["revision"],
            "value": wanted,
        }
        preview = post(harness, base + "/previews", edit, 200)
        assert (preview["before"], preview["after"]) == (saved_value, wanted)
        confirm = harness.read(base)["form"]["confirm"]
        if confirm is not None:
            refused = post(harness, base + "/changes", edit, 422)
            assert refused["code"] == "owner_confirmation_required"
            edit["confirmation"] = confirm
        applying = time.monotonic()
        job = post(harness, base + "/changes", edit, 202)
        path = "/management/operations/" + job["id"]
        moving = {"queued", "reading", "writing", "checking"}
        if setting not in RESTARTING_SETTINGS:
            saved = await settled(harness, path, moving)
            assert saved["state"] == "verified", (saved["state"], saved["code"])
            assert saved["reading"]["value"] == wanted
            confirmed = time.monotonic()
            # The firmware must not restart later either, so watch for longer than its delay.
            await asyncio.wait({task}, timeout=15)
            assert not task.done(), "The connection ended after the change"
            return {"confirm_seconds": round(confirmed - applying, 1)}
        accepted = await settled(harness, path, moving)
        assert accepted["state"] == "restarting", (accepted["state"], accepted["code"])
        await asyncio.wait({task}, timeout=RESTART_SECONDS)
        assert task.done(), "The radio did not restart"
        restarted = time.monotonic()
    await asyncio.sleep(2)
    async with workflow.connected(harness, base):
        saved = await settled(harness, path, {"restarting"})
        assert saved["state"] == "verified", (saved["state"], saved["code"])
        value = saved["reading"]["value"]
        # Opening the port can start some boards once more.
        assert value >= wanted if setting == "restart" else value == wanted
        return {
            "restarted_after_seconds": round(restarted - applying, 1),
            "confirm_seconds": round(time.monotonic() - applying, 1),
        }


async def put_section_back(
    port: str,
    original: Radio,
    kind: type[LocalSectionExchange[Any]],
    saved: Callable[[Radio], int],
) -> bool:
    """Restore one setting directly if the workflow could not. Return whether it had to."""
    async with direct(port) as link:
        now = await inspect(link)
        if now.node != original.node:
            raise SystemExit("Another radio answered on this port. Nothing was written.")
        if saved(now) == saved(original):
            return False
        key = os.urandom(32)
        read = await exchange(link, now, kind(original.node, revision_key=key))
        result = await exchange(
            link,
            now,
            kind(
                original.node,
                revision_key=key,
                expected_revision=read.revision,
                value=saved(original),
            ),
        )
        if result.state not in {"restarting", "verified"}:
            raise SystemExit("RESTORE FAILED. Set the original value in the Meshtastic app.")
    if result.state == "restarting":
        # The comparison that follows has to read the radio after its restart.
        await asyncio.sleep(15)
    return True


async def change_and_restore(
    args: argparse.Namespace,
    database: Database,
    directory: Path,
    setting: RadioSetting,
    kind: type[LocalSectionExchange[Any]],
    saved: Callable[[Radio], int],
    temporary: int,
) -> dict[str, object]:
    """Try another value of one setting, restore the original, and compare the whole radio."""
    before, report = await baseline(args)
    original = saved(before)
    report["saved_value"] = original
    if args.read_only:
        return {**report, "result": "read only"}
    if original == temporary:
        raise SystemExit("Choose another temporary value. Nothing was written.")
    try:
        workflow = Workflow(database, args.port, before, directory)
        with open_harness(
            database, owner_management_service=workflow.services.owner_management
        ) as harness:
            report["change"] = await change(workflow, harness, setting, original, temporary)
            report["restore"] = await change(workflow, harness, setting, temporary, original)
    finally:
        await asyncio.sleep(1)
        report["restored_directly"] = await retry(
            partial(put_section_back, args.port, before, kind, saved)
        )
    await compare(args, before, report)
    return report


async def retry(action: Callable[[], Coroutine[None, None, bool]]) -> bool:
    """Repeat a direct restoration while the port of a restarting radio settles."""
    for remaining in (2, 1, 0):
        try:
            return await action()
        except RadioTransportError, TimeoutError:
            if not remaining:
                raise
            await asyncio.sleep(5)
    raise AssertionError("unreachable")


async def baseline(args: argparse.Namespace) -> tuple[Radio, dict[str, object]]:
    """Save the radio's private settings, and describe its combination without naming it."""
    async with direct(args.port) as link:
        before = await inspect(link)
    save_private(args.private_dir, "before", before)
    if before.owner.long_name != args.expect_name:
        raise SystemExit("This radio has another name than --expect-name. Nothing was written.")
    if before.role is None:
        raise SystemExit("The radio did not report its device role. Nothing was written.")
    return before, {
        "transport": "serial",
        "board": mesh_pb2.HardwareModel.Name(before.board),
        "board_number": before.board,
        "firmware": before.firmware,
        "role": config_pb2.Config.DeviceConfig.Role.Name(before.role),
        "role_number": before.role,
        "canonical_owner_id": before.owner.id == before.id,
    }


async def compare(args: argparse.Namespace, before: Radio, report: dict[str, object]) -> None:
    """Read everything again, and pass only if the radio is exactly as it was."""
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


def arguments(description: str | None) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--port", required=True, help="The radio's /dev/serial/by-id/ path")
    parser.add_argument("--expect-name", required=True, help="The long name it must report")
    parser.add_argument("--private-dir", required=True, type=Path)
    parser.add_argument("--pause-container", help="A container to stop for the length of the run")
    parser.add_argument("--read-only", action="store_true", help="Stop after the baseline")
    return parser


def run(
    parser: argparse.ArgumentParser,
    qualify: Callable[
        [argparse.Namespace, Database, Path], Coroutine[None, None, dict[str, object]]
    ],
) -> None:
    args = parser.parse_args()
    if not args.port.startswith("/dev/serial/by-id/"):
        parser.error("--port must name one radio by its USB serial number")
    with (
        isolated_database(os.environ["BUNNY_UI_TEST_DATABASE_CONFIG"]) as database,
        TemporaryDirectory() as directory,
        paused(args.pause_container),
    ):
        print(json.dumps(asyncio.run(qualify(args, database, Path(directory))), indent=2))
