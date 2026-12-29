"""Pairing against a fictional Bluetooth service on a private message bus.

This is not acceptance of physical Bluetooth or of the real BlueZ daemon.
"""

import asyncio
import shutil
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Awaitable, Callable
from functools import partial
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest
from bunnyui_radio_io.errors import RadioTransportError
from bunnyui_radio_io.pairing import AGENT_PATH, pair_device
from dbus_fast import BusType, Message, MessageType, RequestNameReply, Variant
from dbus_fast.aio import MessageBus
from direct.test_bluez_recovery import (
    ADDRESS,
    BUS_CONFIGURATION,
    DEVICE,
    OTHER_PATH,
    PATH,
    REGISTRY_SIGNATURE,
    Devices,
    device,
    registry,
)

pytestmark = pytest.mark.skipif(
    shutil.which("dbus-daemon") is None, reason="dbus-daemon is not installed"
)
CODE = 482913


class BlueZ:
    """A service that asks the registered agent for the code, as the real one does."""

    def __init__(self, bus: MessageBus, devices: Devices) -> None:
        self.bus, self.devices = bus, devices
        self.agent: str | None = None
        self.capability: str | None = None
        self.calls: list[str] = []
        self.answers: list[Message] = []
        self.question: tuple[str, str, list[object]] = ("RequestPasskey", "o", [PATH])
        self.tasks: set[asyncio.Task[None]] = set()

    def handle(self, message: Message) -> Message | bool | None:
        if message.message_type != MessageType.METHOD_CALL:
            return None
        if message.member == "GetManagedObjects":
            return Message.new_method_return(message, REGISTRY_SIGNATURE, [registry(self.devices)])
        self.calls.append(str(message.member))
        if message.member == "RegisterAgent":
            assert message.body[0] == AGENT_PATH
            self.agent, self.capability = message.sender, message.body[1]
        elif message.member == "UnregisterAgent":
            self.agent = None
        elif message.member == "Disconnect":
            self.devices[PATH]["Connected"] = Variant("b", False)
        elif message.member == "Pair":
            assert message.interface == DEVICE and message.path == PATH
            task = asyncio.create_task(self.pair(message))
            self.tasks.add(task)
            return True
        return Message.new_method_return(message)

    async def pair(self, message: Message) -> None:
        self.devices[PATH]["Connected"] = Variant("b", True)
        member, signature, body = self.question
        answer = await self.bus.call(
            Message(
                destination=self.agent,
                path=AGENT_PATH,
                interface="org.bluez.Agent1",
                member=member,
                signature=signature,
                body=body,
            )
        )
        assert answer is not None
        self.answers.append(answer)
        good = answer.message_type == MessageType.METHOD_RETURN and answer.body in ([CODE], [])
        if good:
            self.devices[PATH]["Paired"] = Variant("b", True)
            await cast(Any, self.bus).send(Message.new_method_return(message))
        else:
            self.devices[PATH]["Connected"] = Variant("b", False)
            await cast(Any, self.bus).send(
                Message.new_error(message, "org.bluez.Error.AuthenticationFailed", "failed")
            )


def play(
    directory: Path,
    scenario: Callable[[BlueZ], Awaitable[None]],
    devices: Devices | None = None,
) -> None:
    async def run() -> None:
        configuration = directory / "bus.conf"
        configuration.write_text(BUS_CONFIGURATION.format(socket=directory / "bus"))
        daemon = await asyncio.create_subprocess_exec(
            "dbus-daemon",
            f"--config-file={configuration}",
            "--nofork",
            "--nopidfile",
            "--print-address",
            stdin=DEVNULL,
            stdout=PIPE,
        )
        bus: MessageBus | None = None
        try:
            async with asyncio.timeout(30):
                assert daemon.stdout is not None
                address = (await daemon.stdout.readline()).decode().strip()
                assert address.startswith(f"unix:path={directory}/bus")

                def private_bus(*, bus_type: BusType) -> MessageBus:
                    assert bus_type == BusType.SYSTEM
                    return MessageBus(bus_address=address)

                bus = await MessageBus(bus_address=address).connect()
                service = BlueZ(bus, devices or {PATH: device(connected=False, paired=False)})
                bus.add_message_handler(service.handle)
                assert await bus.request_name("org.bluez") == RequestNameReply.PRIMARY_OWNER
                with patch("dbus_fast.aio.MessageBus", private_bus):
                    await scenario(service)
            for task in service.tasks:
                task.cancel()
            await asyncio.gather(*service.tasks, return_exceptions=True)
        finally:
            if bus is not None:
                bus.disconnect()
            daemon.kill()
            await daemon.wait()

    asyncio.run(run())


async def give(code: int | None) -> int | None:
    return code


async def never() -> int | None:
    raise AssertionError("no code was needed")


def test_the_code_pairs_the_picked_radio_and_leaves_it_free(tmp_path: Path) -> None:
    async def scenario(bluez: BlueZ) -> None:
        asked: list[bool] = []

        async def ask() -> int:
            # Pairing had begun, because only then does the radio show its code.
            asked.append(bluez.calls[-1] == "Pair")
            return CODE

        await pair_device(ADDRESS, ask)
        assert asked == [True] and bluez.capability == "KeyboardOnly"
        assert bluez.calls == ["RegisterAgent", "Pair", "UnregisterAgent", "Disconnect"]
        assert bluez.devices[PATH]["Paired"].value is True
        assert bluez.devices[PATH]["Connected"].value is False

    play(tmp_path, scenario)


@pytest.mark.parametrize(
    ("code", "expected"), [(111111, "ble_code_refused"), (None, "ble_code_missing")]
)
def test_a_wrong_and_a_missing_code_are_told_apart(
    tmp_path: Path, code: int | None, expected: str
) -> None:
    async def scenario(bluez: BlueZ) -> None:
        with pytest.raises(RadioTransportError) as raised:
            await pair_device(ADDRESS, partial(give, code))
        assert raised.value.code == expected
        assert bluez.agent is None and bluez.devices[PATH]["Paired"].value is False

    play(tmp_path, scenario)


def test_a_radio_without_a_code_needs_no_question(tmp_path: Path) -> None:
    async def scenario(bluez: BlueZ) -> None:
        bluez.question = ("RequestAuthorization", "o", [PATH])
        await pair_device(ADDRESS, never)
        assert bluez.devices[PATH]["Paired"].value is True

    play(tmp_path, scenario)


@pytest.mark.parametrize(
    "question",
    [
        ("RequestPasskey", "o", [OTHER_PATH]),
        ("RequestAuthorization", "o", [OTHER_PATH]),
        ("RequestConfirmation", "ou", [PATH, 123456]),
        ("RequestPinCode", "o", [PATH]),
        ("AuthorizeService", "os", [PATH, "fictional"]),
    ],
)
def test_every_other_question_is_refused(
    tmp_path: Path, question: tuple[str, str, list[object]]
) -> None:
    async def scenario(bluez: BlueZ) -> None:
        bluez.question = question
        with pytest.raises(RadioTransportError) as raised:
            await pair_device(ADDRESS, never)
        assert raised.value.code == "ble_pairing_failed"
        assert bluez.answers[0].error_name == "org.bluez.Error.Rejected"

    play(tmp_path, scenario)


def test_a_paired_radio_is_left_alone(tmp_path: Path) -> None:
    async def scenario(bluez: BlueZ) -> None:
        await pair_device(ADDRESS, never)
        assert bluez.calls == []

    play(tmp_path, scenario, {PATH: device(connected=False, paired=True)})


def test_a_radio_that_another_program_uses_is_left_alone(tmp_path: Path) -> None:
    async def scenario(bluez: BlueZ) -> None:
        with pytest.raises(RadioTransportError) as raised:
            await pair_device(ADDRESS, never)
        assert raised.value.code == "ble_device_in_use" and bluez.calls == []

    play(tmp_path, scenario, {PATH: device(connected=True, paired=False)})


def test_a_person_who_leaves_ends_the_attempt(tmp_path: Path) -> None:
    async def scenario(bluez: BlueZ) -> None:
        shown = asyncio.Event()

        async def ask() -> int:
            shown.set()
            await asyncio.sleep(60)
            return CODE

        task = asyncio.create_task(pair_device(ADDRESS, ask))
        await shown.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert bluez.calls[-2:] == ["CancelPairing", "UnregisterAgent"]

    play(tmp_path, scenario)


def test_an_unknown_radio_is_looked_for_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked: list[tuple[str, float]] = []

    async def find(address: str, timeout: float) -> None:
        looked.append((address, timeout))

    monkeypatch.setattr("bleak.BleakScanner.find_device_by_address", find)

    async def scenario(bluez: BlueZ) -> None:
        with pytest.raises(RadioTransportError) as raised:
            await pair_device(ADDRESS, never)
        assert raised.value.code == "ble_device_unavailable" and bluez.calls == []

    play(tmp_path, scenario, {OTHER_PATH: device("02:00:00:00:00:09", paired=False)})
    assert looked == [(ADDRESS, 20.0)]
