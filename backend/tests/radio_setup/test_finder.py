"""The finder names radios and never opens one."""

import asyncio
import json
import os
import socket
import sys
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from bunnyui.domain.radio_setup import FoundRadio, RadioAddress, RadioSearch, SavedRadio
from bunnyui.runtime import device_access, finder
from bunnyui.runtime.finder import Finder, FinderConfig, network_radios, run_finder, usb_radios
from bunnyui.runtime.finder_link import SocketFinder, finder_path, ping
from bunnyui_meshtastic_direct.transport import SERVICE_UUID
from zeroconf._dns import DNSPointer
from zeroconf._protocol.outgoing import DNSOutgoing
from zeroconf.asyncio import AsyncServiceInfo, AsyncZeroconf

ESPRESSIF = "usb-Espressif_USB_JTAG_serial_debug_unit_02:00:00:00:4C:1F-if00"
RAK = "usb-RAKwireless_WisCore_RAK4631_Board_0123456789ABCDEF-if00"
CP2102 = "usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0"
DNS_ANSWER, DNS_POINTER, DNS_INTERNET = 0x8400, 12, 1

_opened: list[str] | None = None


def _record(event: str, arguments: tuple[Any, ...]) -> None:
    if _opened is not None and event == "open":
        _opened.append(str(arguments[0]))


# An audit hook cannot be removed, so there is one, and it records only inside a test.
sys.addaudithook(_record)


@pytest.fixture
def opened() -> Iterator[list[str]]:
    global _opened
    _opened = []
    yield _opened
    _opened = None


@pytest.fixture
def devices(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """Devices of a fictional host. A pseudoterminal stands in for a USB serial port."""
    controller, port = os.openpty()
    number = os.major(os.fstat(port).st_rdev)
    monkeypatch.setattr(device_access, "USB_SERIAL_MAJORS", frozenset({number}))
    directory = tmp_path / "serial" / "by-id"
    directory.mkdir(parents=True)
    for name, port_name in ((ESPRESSIF, "ttyACM0"), (RAK, "ttyACM1"), (CP2102, "ttyUSB0")):
        (tmp_path / port_name).symlink_to(os.ttyname(port))
        (directory / name).symlink_to(f"../../{port_name}")
    yield tmp_path
    os.close(controller)
    os.close(port)


def test_usb_ports_are_named_and_never_opened(devices: Path, opened: list[str]) -> None:
    directory = devices / "serial" / "by-id"
    (directory / "usb-Fictional_Disk-if00").symlink_to("/dev/null")
    (directory / "usb-Gone_Board_0001-if00").symlink_to(devices / "missing")
    (directory / "usb-Regular_File_0001-if00").write_text("")
    opened.clear()
    found = usb_radios(devices)
    assert opened == []
    assert [
        (radio.endpoint, radio.name, radio.serial_ending, radio.port_name) for radio in found
    ] == [
        ("/dev/serial/by-id/" + ESPRESSIF, "ESP32 board", "4C1F", "ttyACM0"),
        ("/dev/serial/by-id/" + RAK, "RAKwireless WisCore RAK4631 Board", "CDEF", "ttyACM1"),
        # Every such chip leaves the factory with 0001, so that number tells nothing.
        ("/dev/serial/by-id/" + CP2102, "Board with a CP2102 chip", None, "ttyUSB0"),
    ]


@pytest.mark.parametrize(
    ("entry", "name", "ending"),
    [
        ("usb-1a86_USB_Serial-if00-port0", "Board with a WCH chip", None),
        ("usb-1a86_USB_Single_Serial_FICT012345-if00", "Board with a WCH chip", "2345"),
        (
            "usb-Silicon_Labs_CP2102N_USB_to_UART_Bridge_Controller_00fict7788-if00-port0",
            "Board with a CP2102N chip",
            "7788",
        ),
        # A board that names itself keeps its name, whatever its chip is.
        (
            "usb-Silicon_Labs_Fictional_Board_A1B2C3-if00-port0",
            "Silicon Labs Fictional Board",
            "B2C3",
        ),
        (
            "usb-Espressif_Systems_Fictional_S3_A1B2C3-if00",
            "Espressif Systems Fictional S3",
            "B2C3",
        ),
    ],
)
def test_a_chip_is_named_as_a_chip_and_never_as_a_product(
    devices: Path, entry: str, name: str, ending: str | None
) -> None:
    (devices / "serial/by-id" / entry).symlink_to("../../ttyACM0")
    found = {radio.endpoint: radio for radio in usb_radios(devices)}
    radio = found["/dev/serial/by-id/" + entry]
    assert (radio.name, radio.serial_ending) == (name, ending)


def test_a_port_with_another_name_is_listed_without_it(devices: Path) -> None:
    entry = "usb-Fictional_Radio_A1B2C3-if00"
    (devices / "serial/by-id" / entry).symlink_to(os.path.realpath(devices / "ttyACM0"))
    (radio,) = (radio for radio in usb_radios(devices) if radio.endpoint.endswith(entry))
    assert radio.port_name is None


def test_a_board_without_a_serial_number_keeps_its_whole_name(devices: Path) -> None:
    (devices / "serial/by-id/usb-Fictional_Maker_Radio-if00").symlink_to(
        os.readlink(devices / "serial/by-id" / RAK)
    )
    names = {radio.name: radio.serial_ending for radio in usb_radios(devices)}
    assert names["Fictional Maker Radio"] is None


def test_a_host_without_ports_has_an_empty_answer(tmp_path: Path) -> None:
    assert usb_radios(tmp_path) == ()


def bluetooth(name: str | None, services: list[str], rssi: int) -> SimpleNamespace:
    return SimpleNamespace(local_name=name, service_uuids=services, rssi=rssi)


def test_bluetooth_lists_only_radios_with_the_nearest_first(
    monkeypatch: pytest.MonkeyPatch, opened: list[str]
) -> None:
    asked: list[tuple[float, dict[str, object]]] = []

    async def discover(seconds: float, **options: object) -> dict[str, object]:
        asked.append((seconds, options))

        def device(address: str) -> SimpleNamespace:
            return SimpleNamespace(address=address, name=None)

        return {
            "1": (device("02:00:00:00:00:01"), bluetooth("Far\n_0001", [SERVICE_UUID], -90)),
            "2": (device("02:00:00:00:00:02"), bluetooth("Near_0002", [SERVICE_UUID], -40)),
            "3": (device("02:00:00:00:00:03"), bluetooth("Headphones", ["180f"], -30)),
            "4": (device("02:00:00:00:ab:04"), bluetooth(None, [SERVICE_UUID], -95)),
            "5": (device("02:00:00:00:00:05"), bluetooth("Closest", [SERVICE_UUID], 0)),
        }

    monkeypatch.setattr("bleak.BleakScanner.discover", discover)
    found = asyncio.run(finder.bluetooth_radios())
    assert opened == []
    assert [(radio.name, radio.endpoint, radio.signal) for radio in found] == [
        ("Closest", "02:00:00:00:00:05", 0),
        ("Near_0002", "02:00:00:00:00:02", -40),
        ("Far _0001", "02:00:00:00:00:01", -90),
        ("Radio AB04", "02:00:00:00:AB:04", -95),
    ]
    assert asked[0][0] == finder.BLUETOOTH_SECONDS
    assert asked[0][1]["service_uuids"] == [SERVICE_UUID]


def test_network_radios_come_from_their_announcements(monkeypatch: pytest.MonkeyPatch) -> None:
    """The announcements stay on the loopback interface of this computer."""
    monkeypatch.setattr(finder, "NETWORK_SECONDS", 1.5)

    def announcement(name: str, address: str, words: dict[str, str]) -> AsyncServiceInfo:
        return AsyncServiceInfo(
            finder.SERVICE_TYPE,
            f"{name}.{finder.SERVICE_TYPE}",
            addresses=[socket.inet_aton(address)],
            port=4403,
            properties=words,
            server=f"{name}.local.",
        )

    asked: list[str] = []
    resolve = finder._resolved  # pyright: ignore[reportPrivateUsage]

    def record(network: AsyncZeroconf, name: str) -> Awaitable[tuple[FoundRadio, ...]]:
        asked.append(name)
        return resolve(network, name)

    monkeypatch.setattr(finder, "_resolved", record)

    async def scenario() -> tuple[FoundRadio, ...]:
        async with AsyncZeroconf(interfaces=["127.0.0.1"]) as host:
            for info in (
                announcement("One", "192.168.77.20", {"shortname": "HL", "id": "!0A0B0C0D"}),
                announcement("Two", "192.168.77.21", {"shortname": "", "id": "someone"}),
                announcement("Public", "203.0.113.9", {"shortname": "NO", "id": "!00000009"}),
                announcement("Server", "8.8.8.8", {"shortname": "NO", "id": "!00000008"}),
            ):
                await (await cast(Any, host).async_register_service(info))
            search = asyncio.create_task(network_radios(["127.0.0.1"]))
            await asyncio.sleep(0.5)
            # Any device can announce a name that the library refuses.
            broken = DNSOutgoing(DNS_ANSWER)
            name = f"Broken\x07.{finder.SERVICE_TYPE}"
            broken.add_answer_at_time(
                DNSPointer(finder.SERVICE_TYPE, DNS_POINTER, DNS_INTERNET, 120, name), 0
            )
            host.zeroconf.async_send(broken)
            found = await search
            assert name in asked
            return found

    found = asyncio.run(scenario())
    assert [
        (radio.endpoint, radio.name, radio.node_id) for radio in found if radio.name != "NO"
    ] == [
        ("192.168.77.20", "HL", "!0a0b0c0d"),
        ("192.168.77.21", "Radio", None),
    ]
    assert "8.8.8.8" not in {radio.endpoint for radio in found}


type Search = Callable[[], Awaitable[tuple[FoundRadio, ...]]]


def ask(directory: Path, searches: dict[str, Search], *ways: str) -> list[RadioSearch]:
    """Run the finder's own server, and ask it as the app does."""

    async def scenario() -> list[RadioSearch]:
        stop = asyncio.Event()
        config = SimpleNamespace(directory=directory, searches=lambda: searches)
        task = asyncio.create_task(run_finder(config, stop))  # pyright: ignore[reportArgumentType]
        while not finder_path(directory).exists():
            await asyncio.sleep(0.01)
        assert finder_path(directory).stat().st_mode & 0o777 == 0o660
        assert await asyncio.to_thread(ping, directory)
        client = SocketFinder(directory)
        answers = [await asyncio.to_thread(client.search, way) for way in ways]  # pyright: ignore[reportArgumentType]
        stop.set()
        await task
        return answers

    return asyncio.run(scenario())


def test_the_app_receives_what_the_finder_found(tmp_path: Path) -> None:
    radio = FoundRadio("tcp", "192.168.77.20", "Fictional", node_id="!0a0b0c0d", signal=None)
    usb = FoundRadio(
        "serial", "/dev/serial/by-id/" + RAK, "Board", serial_ending="CDEF", port_name="ttyACM1"
    )

    async def network() -> tuple[FoundRadio, ...]:
        return (radio,) * 40

    async def ports() -> tuple[FoundRadio, ...]:
        return (usb,)

    answers = ask(tmp_path, {"tcp": network, "serial": ports}, "tcp", "serial", "ble")
    assert answers == [
        RadioSearch("tcp", "ready", (radio,) * 32),
        RadioSearch("serial", "ready", (usb,)),
        RadioSearch("ble", "not_set_up"),
    ]
    # The socket leaves with its process.
    assert not finder_path(tmp_path).exists() and not ping(tmp_path)


def test_only_the_finder_and_the_owner_of_its_directory_may_ask(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    person = os.getuid()
    # In its container the finder has another user than the app, which owns the directory.
    monkeypatch.setattr(os, "getuid", lambda: person + 1)
    assert ask(tmp_path, {}, "ble") == [RadioSearch("ble", "not_set_up")]

    def stranger(_writer: asyncio.StreamWriter) -> int:
        return person + 2

    monkeypatch.setattr(finder, "peer_user", stranger)
    with pytest.raises(AssertionError):
        ask(tmp_path, {}, "ble")


def test_a_failed_search_says_nothing_about_the_device(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    async def broken() -> tuple[FoundRadio, ...]:
        raise OSError("private address 02:00:00:00:00:01")

    assert ask(tmp_path, {"ble": broken}, "ble") == [RadioSearch("ble", "unavailable")]
    event = json.loads(capsys.readouterr().err)
    assert event == {"event": "radio_search_failed", "way": "ble", "error": "OSError"}


GOOD = {"endpoint": "/dev/serial/by-id/x", "name": "Board", "port": 4403}


def answered(directory: Path, answer: object) -> RadioSearch:
    """Search through a finder that gives this answer."""

    async def scenario() -> RadioSearch:
        async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            await reader.readline()
            writer.write(json.dumps(answer).encode() + b"\n")
            await writer.drain()
            writer.close()

        async with await asyncio.start_unix_server(serve, str(finder_path(directory))):
            return await asyncio.to_thread(SocketFinder(directory).search, "serial")

    return asyncio.run(scenario())


@pytest.mark.parametrize(
    "change",
    [
        {"endpoint": "/dev/../etc/passwd"},
        {"endpoint": "/etc/passwd"},
        {"port": 0},
        {"serial_ending": "12345"},
        {"serial_ending": 4},
        {"port_name": "../ttyACM0"},
        {"port_name": 4},
        {"node_id": "everyone"},
        {"name": None, "endpoint": None},
    ],
)
def test_an_entry_that_no_finder_gives_does_not_hide_the_others(
    tmp_path: Path, change: dict[str, object]
) -> None:
    answer = {"state": "ready", "radios": [GOOD | change, "nonsense", GOOD]}
    radio = FoundRadio("serial", "/dev/serial/by-id/x", "Board")
    assert answered(tmp_path, answer) == RadioSearch("serial", "ready", (radio,))


@pytest.mark.parametrize(
    "answer", [[], {}, {"state": "ready"}, {"state": "ready", "radios": {}}, {"state": "odd"}]
)
def test_the_app_refuses_an_answer_that_no_finder_gives(tmp_path: Path, answer: object) -> None:
    assert answered(tmp_path, answer) == RadioSearch("serial", "unavailable")


def test_the_deployment_decides_which_ways_exist(tmp_path: Path) -> None:
    base = {"BUNNY_UI_FINDER_DIR": str(tmp_path)}
    assert set(FinderConfig.from_env(base).searches()) == {"tcp"}
    assert set(
        FinderConfig.from_env(
            base | {"BUNNY_UI_DEVICE_ROOT": "/dev/host", "BUNNY_UI_BLUETOOTH_ENABLED": "true"}
        ).searches()
    ) == {"tcp", "serial", "ble"}
    with pytest.raises(ValueError):
        FinderConfig.from_env({})


def test_a_second_request_waits_for_the_first() -> None:
    running, most = 0, 0

    async def slow() -> tuple[FoundRadio, ...]:
        nonlocal running, most
        running += 1
        most = max(most, running)
        await asyncio.sleep(0.05)
        running -= 1
        return ()

    async def scenario() -> None:
        server = Finder({"ble": slow}, frozenset())
        line = b'{"search": "ble"}\n'
        await asyncio.gather(*(server._answer(line) for _ in range(3)))  # pyright: ignore[reportPrivateUsage]

    asyncio.run(scenario())
    assert most == 1


USB = "/dev/serial/by-id/usb-Fictional_Board_A1B2C3-if00"


def saved(name: str, address: RadioAddress, *, enabled: bool) -> SavedRadio:
    return SavedRadio("source-" + name, "!00000001", address, name, enabled)


def known(radio: FoundRadio, *radios: SavedRadio) -> tuple[str | None, str | None]:
    found = radio.known_from(radios)
    return found.source_id, found.source_name


def test_a_found_radio_has_the_name_of_its_connection() -> None:
    radio = FoundRadio("serial", USB, "ESP32 board", serial_ending="B2C3")
    port = RadioAddress("serial", USB)
    on, off = saved("On", port, enabled=True), saved("Off", port, enabled=False)
    assert known(radio) == (None, None)
    assert known(radio, off) == (None, "Off")
    assert known(radio, off, on) == ("source-On", "On")
    # Two earlier names for one board would be a guess.
    assert known(radio, off, saved("Older", port, enabled=False)) == (None, None)
    # Without a number of its own, another board can have the same address.
    assert known(replace(radio, serial_ending=None), off) == (None, None)
    assert known(replace(radio, serial_ending=None), on) == ("source-On", "On")


def test_a_network_address_alone_does_not_name_an_earlier_radio() -> None:
    address = RadioAddress("tcp", "192.168.77.20")
    radio = FoundRadio("tcp", "192.168.77.20", "HL", node_id="!00000001")
    off = saved("Off", address, enabled=False)
    assert known(radio, off) == (None, "Off")
    assert known(replace(radio, node_id=None), off) == (None, None)
    assert known(replace(radio, node_id="!00000002"), off) == (None, None)
    # The ID also finds the radio that is connected in another way.
    assert known(radio, saved("Cable", RadioAddress("serial", USB), enabled=True)) == (
        "source-Cable",
        "Cable",
    )
