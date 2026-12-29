"""Recovery of a host-reserved Bluetooth device against simulated BlueZ registries.

Most cases use an in-memory bus. One uses separate collector processes and a private
dbus-daemon. Neither is acceptance of physical Bluetooth or the real BlueZ daemon.
"""

import asyncio
import os
import shutil
import signal
import sys
from asyncio.subprocess import DEVNULL, PIPE, Process
from collections.abc import Callable, Generator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Self, cast
from unittest.mock import patch

import pytest
from bleak.backends.device import BLEDevice
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui_meshtastic_direct.transport import BleRadioLink, RadioTransportError, open_link
from dbus_fast import BusType, Message, MessageFlag, MessageType, RequestNameReply, Variant
from dbus_fast.aio import MessageBus

from .test_transport import FakeBleClient

ADDRESS = "AA:BB:CC:DD:EE:01"
PATH = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_01"
SECOND_ADAPTER_PATH = "/org/bluez/hci1/dev_AA_BB_CC_DD_EE_01"
OTHER_ADDRESS = "AA:BB:CC:DD:EE:02"
OTHER_PATH = "/org/bluez/hci0/dev_AA_BB_CC_DD_EE_02"
OWNER = ":1.7"
DEVICE = "org.bluez.Device1"
REGISTRY_SIGNATURE = "a{oa{sa{sv}}}"
NOT_CONNECTED = "org.bluez.Error.NotConnected"
SETTINGS = DirectSettings("Fictional BLE", "fictional", "ble", ADDRESS, "!00000001")

type Devices = dict[str, dict[str, Variant]]


def device(
    address: str = ADDRESS, *, connected: bool | None = True, paired: bool | None = True
) -> dict[str, Variant]:
    properties = {"Address": Variant("s", address)}
    for name, value in (("Connected", connected), ("Paired", paired)):
        if value is not None:
            properties[name] = Variant("b", value)
    return properties


def registry(devices: Devices) -> dict[str, dict[str, dict[str, Variant]]]:
    return {path: {DEVICE: dict(properties)} for path, properties in devices.items()}


class FakeBlueZ:
    """Registry state that outlives its clients, as the real daemon's does."""

    def __init__(self, devices: Devices | None = None) -> None:
        self.devices: Devices = {PATH: device()} if devices is None else devices
        self.owner: str | None = OWNER
        self.calls: list[str | None] = []
        self.requests: list[tuple[str | None, ...]] = []
        self.registry_flags: list[MessageFlag] = []
        self.open_buses = 0
        self.clients: list[FakeBleClient] = []
        self.release: Callable[[], str | None] = self.end_connection
        self.stall_at: int | None = None
        self.stalled = asyncio.Event()

    def end_connection(self) -> str | None:
        """Answer Disconnect. Return an error name to refuse it instead."""
        self.devices[PATH]["Connected"] = Variant("b", False)
        return None

    def client(self, target: BLEDevice, **options: object) -> FakeBleClient:
        assert self.open_buses == 0, "The temporary bus must close before a client exists"
        assert target.address == ADDRESS and options["pair"] is False
        assert target.details["path"] == PATH
        assert target.details["props"]["Connected"] is False
        self.clients.append(FakeBleClient())
        return self.clients[-1]

    @contextmanager
    def installed(self) -> Generator[None]:
        with (
            patch("dbus_fast.aio.MessageBus", partial(FakeBus, self)),
            patch("bleak.BleakClient", self.client),
        ):
            yield


class FakeBus:
    def __init__(self, bluez: FakeBlueZ, *, bus_type: BusType) -> None:
        assert bus_type == BusType.SYSTEM
        self.bluez = bluez
        self.disconnect_requested = False

    async def connect(self) -> Self:
        self.bluez.open_buses += 1
        return self

    async def call(self, message: Message) -> Message:
        bluez = self.bluez
        bluez.calls.append(message.member)
        reading = message.member == "GetManagedObjects"
        if reading:
            # Recorded as well as asserted, because the transport turns an assertion
            # raised in here into a finite failure code.
            bluez.registry_flags.append(message.flags)
            assert message.flags == (
                MessageFlag.NO_AUTOSTART if self.disconnect_requested else MessageFlag.NONE
            )
        else:
            self.disconnect_requested = True
            bluez.requests.append(
                (message.destination, message.path, message.interface, message.member)
            )
        if len(bluez.calls) == bluez.stall_at:
            bluez.stalled.set()
            await asyncio.Event().wait()
        if reading:
            assert message.destination == "org.bluez" and message.path == "/"
            if bluez.owner == "":
                # Message may refuse an empty sender, which would hide the recovery guard.
                malformed = SimpleNamespace(
                    message_type=MessageType.METHOD_RETURN,
                    sender="",
                    body=[registry(bluez.devices)],
                )
                return cast(Message, malformed)
            return Message(
                message_type=MessageType.METHOD_RETURN,
                reply_serial=1,
                sender=bluez.owner,
                signature=REGISTRY_SIGNATURE,
                body=[registry(bluez.devices)],
            )
        error = bluez.release()
        if error is None:
            return Message(
                message_type=MessageType.METHOD_RETURN, reply_serial=1, sender=bluez.owner
            )
        return Message(
            message_type=MessageType.ERROR,
            error_name=error,
            reply_serial=1,
            sender=bluez.owner,
            signature="s",
            body=["fictional-private-backend-text"],
        )

    def disconnect(self) -> None:
        self.bluez.open_buses -= 1


ONE_DISCONNECT = [(OWNER, PATH, DEVICE, "Disconnect")]


async def attempt(bluez: FakeBlueZ, allowed: Callable[[], bool] | None) -> str | None:
    """Open and close one link, returning its finite failure code, if any."""
    code = None
    with bluez.installed():
        try:
            async with open_link(SETTINGS, ble_recovery_allowed=allowed) as link:
                await link.write(b"safe-handshake")
        except RadioTransportError as error:
            assert str(error) == error.code
            code = error.code
    assert bluez.open_buses == 0
    return code


def test_disconnected_device_opens_without_consulting_recovery() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ({PATH: device(connected=False)})

        def unexpected() -> bool:
            raise AssertionError("A free device needs no recovery authority")

        assert await attempt(bluez, unexpected) is None
        assert bluez.calls == ["GetManagedObjects"] and len(bluez.clients) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("allowed", [None, lambda: False])
def test_connected_device_without_authority_is_left_alone(
    allowed: Callable[[], bool] | None,
) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        for _ in range(3):
            assert await attempt(bluez, allowed) == "ble_device_in_use"
        assert bluez.calls == ["GetManagedObjects"] * 3
        assert bluez.devices[PATH]["Connected"].value is True and not bluez.clients

    asyncio.run(scenario())


def test_reserved_device_is_disconnected_once_and_confirmed_before_connecting() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ({OTHER_PATH: device(OTHER_ADDRESS), PATH: device()})
        code = await attempt(bluez, lambda: True)
        # Confirmation must never start a replacement daemon.
        assert bluez.registry_flags == [MessageFlag.NONE, MessageFlag.NO_AUTOSTART]
        assert code is None
        assert bluez.calls == ["GetManagedObjects", "Disconnect", "GetManagedObjects"]
        assert bluez.requests == ONE_DISCONNECT
        assert bluez.devices[OTHER_PATH]["Connected"].value is True
        assert len(bluez.clients) == 1 and bluez.clients[0].writes == [b"safe-handshake"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "devices,code",
    [
        ({}, "ble_device_unavailable"),
        ({OTHER_PATH: device(OTHER_ADDRESS)}, "ble_device_unavailable"),
        ({PATH: device(), SECOND_ADAPTER_PATH: device()}, "ble_device_unavailable"),
        ({PATH: device(connected=None)}, "ble_device_unavailable"),
        ({PATH: device(paired=False)}, "ble_device_in_use"),
        ({PATH: device(paired=None)}, "ble_device_in_use"),
        ({PATH: device(connected=False, paired=False)}, "ble_pairing_required"),
        ({PATH: device(connected=False, paired=None)}, "ble_pairing_required"),
    ],
)
def test_authority_never_acts_on_an_unproven_device(devices: Devices, code: str) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ(devices)
        assert await attempt(bluez, lambda: True) == code
        assert bluez.calls == ["GetManagedObjects"] and not bluez.clients

    asyncio.run(scenario())


def test_authority_that_expires_during_the_registry_read_prevents_the_request() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        # True until BlueZ is asked anything, so an early check would wrongly pass.
        assert await attempt(bluez, lambda: not bluez.calls) == "ble_device_in_use"
        assert not bluez.requests and not bluez.clients

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "owner", [None, "", "org.bluez"], ids=["missing", "empty", "well-known-name"]
)
def test_daemon_without_a_unique_name_never_receives_a_disconnect(owner: str | None) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        bluez.owner = owner
        code = await attempt(bluez, lambda: True)
        assert not bluez.requests and not bluez.clients
        assert bluez.calls == ["GetManagedObjects"]
        assert bluez.devices[PATH]["Connected"].value is True
        assert code == "ble_recovery_failed"

    asyncio.run(scenario())


@pytest.mark.parametrize("ended", [True, False])
def test_not_connected_reply_is_accepted_only_after_confirmation(ended: bool) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()

        def release() -> str:
            if ended:
                bluez.end_connection()
            return NOT_CONNECTED

        bluez.release = release
        assert await attempt(bluez, lambda: True) == (None if ended else "ble_recovery_failed")
        assert bluez.calls == ["GetManagedObjects", "Disconnect", "GetManagedObjects"]
        assert len(bluez.clients) == ended

    asyncio.run(scenario())


def test_rejected_or_broken_disconnect_fails_without_backend_text() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()

        def broken() -> str:
            raise EOFError("fictional-private-backend-text")

        for release in (lambda: "org.bluez.Error.Failed", broken):
            bluez.release = release
            assert await attempt(bluez, lambda: True) == "ble_recovery_failed"
        assert bluez.requests == ONE_DISCONNECT * 2 and not bluez.clients

    asyncio.run(scenario())


def test_each_attempt_sends_at_most_one_disconnect_when_the_device_stays_connected() -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        bluez.release = lambda: None
        for count in range(1, 4):
            assert await attempt(bluez, lambda: True) == "ble_recovery_failed"
            assert bluez.requests == ONE_DISCONNECT * count
        assert not bluez.clients
        bluez.release = bluez.end_connection
        assert await attempt(bluez, lambda: True) is None
        assert bluez.requests == ONE_DISCONNECT * 4 and len(bluez.clients) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "owner,devices",
    [
        (":1.8", {PATH: device(connected=False)}),
        (OWNER, {SECOND_ADAPTER_PATH: device(connected=False)}),
        (OWNER, {PATH: device(OTHER_ADDRESS, connected=False)}),
        (OWNER, {PATH: device(connected=False), SECOND_ADAPTER_PATH: device(connected=False)}),
        (OWNER, {PATH: device(connected=False, paired=False)}),
        (OWNER, {PATH: device(connected=False, paired=None)}),
        (OWNER, {PATH: device(connected=None)}),
        (OWNER, {}),
    ],
    ids=["owner", "path", "address", "ambiguous", "unpaired", "pairing", "state", "removed"],
)
def test_registry_changes_during_recovery_are_refused(owner: str, devices: Devices) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()

        def release() -> None:
            bluez.owner, bluez.devices = owner, devices

        bluez.release = release
        assert await attempt(bluez, lambda: True) == "ble_recovery_failed"
        assert bluez.requests == ONE_DISCONNECT and not bluez.clients

    asyncio.run(scenario())


@pytest.mark.parametrize("cancelled", [False, True])
@pytest.mark.parametrize("stall_at", [1, 2, 3], ids=["registry", "disconnect", "confirmation"])
def test_stalled_recovery_closes_the_bus_and_a_later_attempt_recovers(
    stall_at: int, cancelled: bool
) -> None:
    async def scenario() -> None:
        bluez = FakeBlueZ()
        bluez.stall_at = stall_at
        timeout = 30 if cancelled else 0.05

        def bounded(_configured: float) -> BleRadioLink:
            return BleRadioLink(timeout)

        async with asyncio.timeout(5):
            with patch("bunnyui_meshtastic_direct.transport.BleRadioLink", bounded):
                opening = asyncio.create_task(attempt(bluez, lambda: True))
                await bluez.stalled.wait()
                if cancelled:
                    opening.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await opening
                else:
                    assert await opening == "connect_timeout"
            assert bluez.open_buses == 0 and not bluez.clients
            bluez.stall_at = None
            assert await attempt(bluez, lambda: True) is None
        # A stalled request may or may not take effect, so the next attempt asks again.
        assert bluez.requests == ONE_DISCONNECT * (2 if stall_at == 2 else 1)
        assert len(bluez.clients) == 1

    asyncio.run(scenario())


# The remaining code runs separate collector processes on a private dbus-daemon.

BUS_CONFIGURATION = """<!DOCTYPE busconfig PUBLIC
 "-//freedesktop//DTD D-Bus Bus Configuration 1.0//EN"
 "http://www.freedesktop.org/standards/dbus/1.0/busconfig.dtd">
<busconfig>
  <type>session</type>
  <listen>unix:path={socket}</listen>
  <auth>EXTERNAL</auth>
  <policy context="default">
    <allow send_destination="*" eavesdrop="true"/>
    <allow eavesdrop="true"/>
    <allow own="*"/>
  </policy>
</busconfig>
"""


def collector_process() -> None:
    """Child entry point: open one link, print the outcome, and hold it until killed."""
    address, authority = sys.argv[1:]

    def private_bus(*, bus_type: BusType) -> MessageBus:
        # An explicit address means this process cannot reach the host's buses.
        assert bus_type == BusType.SYSTEM
        return MessageBus(bus_address=address)

    class BusClient(FakeBleClient):
        async def connect(self) -> None:
            self.bus = private_bus(bus_type=BusType.SYSTEM)
            await self.bus.connect()
            reply = await self.bus.call(
                Message(destination="org.bluez", path=PATH, interface=DEVICE, member="Connect")
            )
            assert reply.message_type == MessageType.METHOD_RETURN
            await super().connect()

    def client(_target: BLEDevice, **_options: object) -> FakeBleClient:
        return BusClient()

    async def collect() -> None:
        try:
            async with open_link(SETTINGS, ble_recovery_allowed=lambda: authority == "reserved"):
                print("connected", flush=True)
                await asyncio.Event().wait()
        except RadioTransportError as error:
            print(error.code, flush=True)

    with patch("dbus_fast.aio.MessageBus", private_bus), patch("bleak.BleakClient", client):
        asyncio.run(collect())


@pytest.mark.skipif(shutil.which("dbus-daemon") is None, reason="dbus-daemon is not installed")
def test_replacement_for_a_killed_collector_needs_authority_on_a_private_bus() -> None:
    async def scenario(directory: Path) -> None:
        processes: list[Process] = []
        devices: Devices = {
            PATH: device(connected=False),
            OTHER_PATH: device(OTHER_ADDRESS),
        }
        requests: list[tuple[str | None, str | None]] = []

        def answer(message: Message) -> Message | None:
            if message.message_type != MessageType.METHOD_CALL:
                return None
            if message.member == "GetManagedObjects":
                return Message.new_method_return(message, REGISTRY_SIGNATURE, [registry(devices)])
            if message.interface == DEVICE and message.path in devices:
                requests.append((message.path, message.member))
                devices[message.path]["Connected"] = Variant("b", message.member == "Connect")
                return Message.new_method_return(message)
            return None

        async def start(*command: str, env: dict[str, str] | None = None) -> tuple[Process, str]:
            """Start an owned process and return the first line it prints."""
            process = await asyncio.create_subprocess_exec(
                *command, stdin=DEVNULL, stdout=PIPE, env=env
            )
            processes.append(process)
            assert process.stdout is not None
            return process, (await process.stdout.readline()).decode().strip()

        configuration = directory / "bus.conf"
        configuration.write_text(BUS_CONFIGURATION.format(socket=directory / "bus"))
        bluez: MessageBus | None = None
        try:
            async with asyncio.timeout(60):
                _, address = await start(
                    "dbus-daemon",
                    f"--config-file={configuration}",
                    "--nofork",
                    "--nopidfile",
                    "--print-address",
                )
                assert address.startswith(f"unix:path={directory}/bus")
                bluez = MessageBus(bus_address=address)
                await bluez.connect()
                bluez.add_message_handler(answer)
                assert await bluez.request_name("org.bluez") == RequestNameReply.PRIMARY_OWNER

                async def collector(authority: str) -> tuple[Process, str]:
                    return await start(
                        sys.executable,
                        "-c",
                        f"from {__name__} import collector_process; collector_process()",
                        address,
                        authority,
                        env={
                            **os.environ,
                            "PYTHONPATH": os.pathsep.join(path for path in sys.path if path),
                            "DBUS_SYSTEM_BUS_ADDRESS": address,
                            "DBUS_SESSION_BUS_ADDRESS": address,
                        },
                    )

                first, outcome = await collector("reserved")
                assert outcome == "connected" and requests == [(PATH, "Connect")]
                first.kill()
                assert await first.wait() == -signal.SIGKILL
                # Nothing cleaned up, so the daemon still holds the dead process's connection.
                assert devices[PATH]["Connected"].value is True

                _, outcome = await collector("shared")
                assert outcome == "ble_device_in_use" and requests == [(PATH, "Connect")]

                _, outcome = await collector("reserved")
                assert outcome == "connected"
                assert requests == [(PATH, "Connect"), (PATH, "Disconnect"), (PATH, "Connect")]
                assert devices[OTHER_PATH]["Connected"].value is True
        finally:
            if bluez is not None:
                bluez.disconnect()
            for process in reversed(processes):
                if process.returncode is None:
                    process.kill()
                await process.wait()

    with TemporaryDirectory(prefix="bunnyui-bus-") as directory:
        asyncio.run(scenario(Path(directory)))
