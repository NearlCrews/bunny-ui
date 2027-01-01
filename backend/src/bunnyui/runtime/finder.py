"""Name the radios near this computer, and never open one.

This process runs on the network of the host. It has no database account and no secret, and it
sees the names of devices without the right to open them. It searches only when the app asks,
over a private socket, in one line of JSON for each request.
"""

import asyncio
import ipaddress
import json
import os
import re
import signal
import sys
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import cast

from bunnyui.domain.radio_setup import MAX_FOUND, USB_PORT_NAME, FoundRadio, display_name
from bunnyui.runtime.device_access import BY_ID, usb_port
from bunnyui.runtime.finder_link import (
    MAX_REQUEST_BYTES,
    SEARCH_LIMIT_SECONDS,
    finder_path,
    ping,
)
from bunnyui.runtime.virtual_node_link import peer_user
from bunnyui_meshtastic.identify import advertised_id
from bunnyui_meshtastic_direct.transport import SERVICE_UUID
from bunnyui_radio_io.search import search_bluetooth
from zeroconf import Error as ZeroconfError
from zeroconf import InterfaceChoice, IPVersion, ServiceStateChange, Zeroconf
from zeroconf.asyncio import AsyncServiceBrowser, AsyncServiceInfo, AsyncZeroconf

SERVICE_TYPE = "_meshtastic._tcp.local."
NETWORK_SECONDS = 4.0
RESOLVE_MILLISECONDS = 2000
BLUETOOTH_SECONDS = 8.0
REQUEST_SECONDS = 2.0
_ENTRY = re.compile(r"[A-Za-z0-9_.:+-]{1,200}")
# Many boards do not name themselves, and the USB chip gives its own name instead. The chip is
# all that is known then, so no product is guessed from it.
_CHIPS = (
    (re.compile(r"Espressif USB JTAG serial debug unit"), "ESP32 board"),
    (
        re.compile(r"Silicon Labs (CP21[0-9A-Z]{2,3}) USB to UART Bridge Controller"),
        r"Board with a \1 chip",
    ),
    # 1a86 is the USB number of the maker WCH.
    (re.compile(r"1a86 USB(?: [A-Za-z]+)? Serial"), "Board with a WCH chip"),
)
# The CP21 chips leave the factory with this serial number, so many boards have the same one.
_FACTORY_SERIAL = "0001"

type Found = tuple[FoundRadio, ...]
type Search = Callable[[], Awaitable[Found]]


def usb_radios(device_root: Path) -> Found:
    """Read the names that the host gives to its USB serial ports."""
    directory = device_root / "serial" / "by-id"
    try:
        entries = sorted(entry.name for entry in directory.iterdir())
    except OSError:
        # The host has this directory only while a port is present.
        return ()
    return tuple(
        _usb_radio(name, _port_name(directory / name))
        for name in entries
        if _ENTRY.fullmatch(name) and usb_port(directory / name) is not None
    )


def _port_name(link: Path) -> str | None:
    try:
        name = link.readlink().name
    except OSError:
        return None
    return name if USB_PORT_NAME.fullmatch(name) else None


def _board_name(name: str) -> str:
    for chip, words in _CHIPS:
        if match := chip.fullmatch(name):
            return match.expand(words)
    return display_name(name) or "USB device"


def _usb_radio(entry: str, port_name: str | None) -> FoundRadio:
    """Take the board and its serial number from a name such as usb-Maker_Board_1A2B-if00."""
    label = re.sub(r"-if[0-9]{2}(?:-port[0-9]+)?$", "", entry).removeprefix("usb-")
    board, _, serial = label.rpartition("_")
    # Some boards have no serial number, and then the last word is a part of the name.
    if (
        not board
        or not re.fullmatch(r"[0-9A-Za-z:.-]{4,}", serial)
        or not re.search(r"[0-9]", serial)
    ):
        board, serial = label, ""
    if serial == _FACTORY_SERIAL:
        serial = ""
    ending = re.sub(r"[^0-9A-Za-z]", "", serial)[-4:].upper()
    return FoundRadio(
        "serial",
        BY_ID + entry,
        _board_name(board.replace("_", " ")),
        serial_ending=ending or None,
        port_name=port_name,
    )


async def bluetooth_radios() -> Found:
    seen = await search_bluetooth(SERVICE_UUID, BLUETOOTH_SECONDS)
    # Show the strongest reported signal first, including a measured zero.
    return tuple(
        FoundRadio(
            "ble",
            device.address.upper(),
            display_name(device.name) or "Radio " + device.address[-5:].replace(":", "").upper(),
            signal=device.signal,
        )
        for device in sorted(seen, key=lambda item: (-item.signal, item.address.upper()))
    )


async def network_radios(interfaces: list[str] | InterfaceChoice) -> Found:
    """Ask the local network once who announces a radio. This contacts no radio directly."""
    names: set[str] = set()

    def heard(
        zeroconf: Zeroconf, service_type: str, name: str, state_change: ServiceStateChange
    ) -> None:
        if state_change is not ServiceStateChange.Removed and len(names) < MAX_FOUND:
            names.add(name)

    async with AsyncZeroconf(interfaces=interfaces, ip_version=IPVersion.V4Only) as network:
        browser = AsyncServiceBrowser(network.zeroconf, SERVICE_TYPE, handlers=[heard])
        try:
            await asyncio.sleep(NETWORK_SECONDS)
        finally:
            await browser.async_cancel()
        answers = await asyncio.gather(*(_resolved(network, name) for name in sorted(names)))
        radios = {radio.address.key: radio for found in answers for radio in found}
    return tuple(radios[key] for key in sorted(radios))


async def _resolved(network: AsyncZeroconf, name: str) -> Found:
    """Ask for one announced name. Any device can announce one that the library refuses."""
    try:
        info = AsyncServiceInfo(SERVICE_TYPE, name)
        answered = await info.async_request(network.zeroconf, RESOLVE_MILLISECONDS)
    except ZeroconfError:
        return ()
    return _announced(info) if answered else ()


def _announced(info: AsyncServiceInfo) -> Found:
    if info.port is None or not 1 <= info.port <= 65535:
        return ()
    words = info.decoded_properties
    node_id = advertised_id(words.get("id"))
    name = display_name(words.get("shortname")) or "Radio"
    return tuple(
        FoundRadio("tcp", address, name, port=info.port, node_id=node_id)
        for address in info.parsed_addresses(IPVersion.V4Only)
        # An announcement must not lead this deployment to a server on the internet.
        if _local(address)
    )


def _local(address: str) -> bool:
    value = ipaddress.ip_address(address)
    return value.is_private and not (
        value.is_loopback or value.is_unspecified or value.is_multicast or value.is_reserved
    )


@dataclass(frozen=True)
class FinderConfig:
    directory: Path
    device_root: Path | None
    bluetooth: bool

    @classmethod
    def from_env(cls, values: Mapping[str, str]) -> FinderConfig:
        directory = values.get("BUNNY_UI_FINDER_DIR", "")
        if not directory:
            raise ValueError("a private directory for the finder is required")
        root = values.get("BUNNY_UI_DEVICE_ROOT")
        return cls(
            Path(directory),
            Path(root) if root else None,
            values.get("BUNNY_UI_BLUETOOTH_ENABLED") == "true",
        )

    def searches(self) -> dict[str, Search]:
        """Offer only the ways that this deployment has."""
        ways: dict[str, Search] = {"tcp": lambda: network_radios(InterfaceChoice.Default)}
        root = self.device_root
        if root is not None:

            async def usb() -> Found:
                return await asyncio.to_thread(usb_radios, root)

            ways["serial"] = usb
        if self.bluetooth:
            ways["ble"] = bluetooth_radios
        return ways


class Finder:
    def __init__(self, searches: Mapping[str, Search], users: frozenset[int]) -> None:
        self._searches, self._users = searches, users
        # Two people who search at the same time share the hardware, one after the other.
        self._locks = {way: asyncio.Lock() for way in searches}

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with suppress(OSError, ValueError, TimeoutError, asyncio.IncompleteReadError):
            if peer_user(writer) in self._users:
                async with asyncio.timeout(REQUEST_SECONDS):
                    line = await reader.readuntil(b"\n")
                writer.write(json.dumps(await self._answer(line)).encode() + b"\n")
                await writer.drain()
        writer.close()

    async def _answer(self, line: bytes) -> dict[str, object]:
        request: object = json.loads(line)
        way = cast(dict[str, object], request).get("search") if isinstance(request, dict) else None
        if way == "none":
            return {"state": "ready", "radios": []}
        if not isinstance(way, str) or way not in self._searches:
            return {"state": "not_set_up", "radios": []}
        try:
            async with asyncio.timeout(SEARCH_LIMIT_SECONDS), self._locks[way]:
                found = await self._searches[way]()
        except Exception as error:
            # The text of an error could name a device or an address.
            event = {"event": "radio_search_failed", "way": way, "error": type(error).__name__}
            print(json.dumps(event), file=sys.stderr)
            return {"state": "unavailable", "radios": []}
        return {"state": "ready", "radios": [asdict(radio) for radio in found[:MAX_FOUND]]}


async def run_finder(config: FinderConfig, stop: asyncio.Event) -> None:
    path = finder_path(config.directory)
    path.unlink(missing_ok=True)
    # The app has the user of the directory. The finder can have another one with fewer rights,
    # and then it shares only the group of the directory. Its health check has its own user.
    users = frozenset({os.getuid(), config.directory.stat().st_uid})
    finder = Finder(config.searches(), users)
    server = await asyncio.start_unix_server(finder.serve, str(path), limit=MAX_REQUEST_BYTES)
    path.chmod(0o660)
    try:
        await stop.wait()
    finally:
        server.close()
        path.unlink(missing_ok=True)


async def _main(config: FinderConfig) -> None:
    stop = asyncio.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(number, stop.set)
    await run_finder(config, stop)


def main(arguments: list[str]) -> int:
    try:
        config = FinderConfig.from_env(os.environ)
        if arguments == ["health"]:
            return 0 if ping(config.directory) else 1
        if arguments:
            return 2
        asyncio.run(_main(config))
        return 0
    except Exception as error:
        event = {"event": "finder_failed", "error": type(error).__name__}
        print(json.dumps(event), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
