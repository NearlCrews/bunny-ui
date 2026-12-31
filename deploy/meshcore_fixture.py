"""Synthetic companion and repeater servers inside one owned radio fixture."""

from __future__ import annotations

import argparse
import asyncio
import json
import signal
import struct
from collections.abc import Generator
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if TYPE_CHECKING:
    from deploy.direct_fixture import DirectFixture

FIRST_PORT = 5000
REFERENCE_TIME = int(datetime(2026, 12, 23, 12, tzinfo=UTC).timestamp())
MODES = ("companion", "repeater_log", "repeater_status")
DEVICE_QUERY = b"\x16\x03"
APP_START = b"\x01\x03      BunnyUI"
CONTACT_REQUEST = b"\x04"
CLI_QUERIES = frozenset(
    {
        "ver",
        "get public.key",
        "get role",
        "get name",
        "get repeat",
        "stats-core",
        "stats-radio",
        "stats-packets",
        "board",
    }
)


def key(index: int) -> Ed25519PrivateKey:
    """Publicly reproducible test material, unrelated to any physical device."""
    return Ed25519PrivateKey.from_private_bytes(bytes([index + 1]) * 32)


def public_key(index: int) -> str:
    return key(index).public_key().public_bytes_raw().hex()


def advertisement(index: int) -> bytes:
    signer = key(10)
    public = signer.public_key().public_bytes_raw()
    stamp = struct.pack("<I", REFERENCE_TIME + index)
    app = b"\x92" + struct.pack("<ii", 45_000_000, -84_000_000) + b"Fictional ridge"
    message = public + stamp + app
    return b"\x11\x00" + public + stamp + signer.sign(message) + app


def self_info() -> bytes:
    return (
        b"\x05\x01\x14\x1e"
        + bytes.fromhex(public_key(0))
        + struct.pack("<ii", 45_000_000, -84_000_000)
        + bytes(4)
        + struct.pack("<II", 915_000, 250_000)
        + b"\x0a\x05Fictional companion"
    )


def device_info() -> bytes:
    return (
        b"\x0d\x0a\x20\x04"
        + bytes(4)
        + b"23-Dec-2026".ljust(12, b"\0")
        + b"Synthetic fixture".ljust(40, b"\0")
        + b"v1.19.0".ljust(20, b"\0")
        + b"\x00\x00"
    )


def contact() -> bytes:
    return (
        b"\x03"
        + bytes.fromhex(public_key(10))
        + b"\x02\x00\xff"
        + bytes(64)
        + b"Fictional ridge".ljust(32, b"\0")
        + struct.pack("<IiiI", REFERENCE_TIME, 45_000_000, -84_000_000, REFERENCE_TIME)
    )


def response_frame(payload: bytes) -> bytes:
    return b">" + len(payload).to_bytes(2, "little") + payload


async def read_console_query(reader: asyncio.StreamReader) -> str:
    """The firmware accepts a carriage return, without waiting for a line feed."""
    line = await reader.readuntil(b"\r")
    if len(line) > 160:
        raise ValueError("Synthetic console command exceeded its bound")
    query = line[:-1].decode("ascii")
    if query not in CLI_QUERIES:
        raise ValueError("Unexpected synthetic console command")
    return query


def console_response(query: str, index: int) -> bytes:
    """Use the firmware console's reply prefix, separate from its command echo."""
    values = {
        "ver": "v1.18.0 (Build: 15-Oct-2026)",
        "get public.key": public_key(index),
        "get role": "repeater",
        "get name": "Fictional " + MODES[index].replace("_", " "),
        "get repeat": "on",
        "stats-core": '{"battery_mv":3300,"uptime_secs":120,"queue_len":0}',
        "stats-radio": (
            '{"noise_floor":-110,"last_rssi":-32,"last_snr":12,"tx_air_secs":3,"rx_air_secs":7}'
        ),
        "stats-packets": (
            '{"recv":5,"sent":2,"flood_tx":1,"direct_tx":1,'
            '"flood_rx":5,"direct_rx":0,"recv_errors":0}'
        ),
        "board": "Synthetic fixture",
    }
    setting = "> " if query.startswith("get ") else ""
    return b"  -> " + setting.encode() + values[query].encode() + b"\r\n"


async def serve(directory: Path) -> None:
    settings = json.loads((directory / "state.json").read_text())
    if (
        settings.get("marker") != "bunny-ui-synthetic-direct-v1"
        or settings.get("fixture_only") is not True
        or settings.get("radio_count") != 3
    ):
        raise ValueError("Owned synthetic MeshCore state required")
    stats = {
        mode: {"connections": 0, "requests": 0, "unsafe_requests": 0, "raw_frames": 0}
        for mode in MODES
    }
    state = {"fixture_only": True, "ready": False, "radios": stats}
    tasks: set[asyncio.Task[None]] = set()

    def save() -> None:
        temporary = directory / "status.tmp"
        temporary.write_text(json.dumps(state))
        temporary.replace(directory / "status.json")

    async def connection(
        index: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        mode = MODES[index]
        local = stats[mode]
        local["connections"] += 1
        emitted = False
        try:
            while True:
                if mode == "companion":
                    header = await reader.readexactly(3)
                    size = int.from_bytes(header[1:], "little")
                    if header[:1] != b"<" or not 0 < size <= 512:
                        local["unsafe_requests"] += 1
                        break
                    payload = await reader.readexactly(size)
                    if payload == DEVICE_QUERY:
                        writer.write(response_frame(device_info()))
                    elif payload == APP_START:
                        writer.write(response_frame(self_info()))
                    elif payload == CONTACT_REQUEST:
                        writer.write(response_frame(b"\x02\x01\x00\x00\x00"))
                        writer.write(response_frame(contact()))
                        writer.write(response_frame(b"\x04" + struct.pack("<I", REFERENCE_TIME)))
                    else:
                        local["unsafe_requests"] += 1
                        break
                    if payload == CONTACT_REQUEST and not emitted:
                        for n in range(5):
                            writer.write(response_frame(b"\x88\x08\xa5" + advertisement(n)))
                            local["raw_frames"] += 1
                        emitted = True
                else:
                    try:
                        query = await read_console_query(reader)
                    except ValueError:
                        local["unsafe_requests"] += 1
                        break
                    writer.write(console_response(query, index))
                    if query == "stats-packets" and mode == "repeater_log" and not emitted:
                        for n in range(5):
                            writer.write(
                                b"12:00:00 - 23/12/2026 U RAW: "
                                + advertisement(n).hex().encode()
                                + b"\r\n"
                            )
                            local["raw_frames"] += 1
                        emitted = True
                local["requests"] += 1
                save()
                await writer.drain()
        except asyncio.IncompleteReadError, ConnectionError, UnicodeError, ValueError:
            pass
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            save()

    def accepted(index: int, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(connection(index, reader, writer))
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    servers: list[asyncio.Server] = []
    try:
        for index in range(3):
            servers.append(
                await asyncio.start_server(
                    partial(accepted, index),
                    "0.0.0.0",
                    FIRST_PORT + index,
                    limit=1024,
                )
            )
        state["ready"] = True
        save()
        await stop.wait()
    finally:
        for server in servers:
            server.close()
            await server.wait_closed()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


@contextmanager
def owned_meshcore_radios(image: str) -> Generator[DirectFixture]:
    from deploy.direct_fixture import owned_radios

    with owned_radios(image, radio_count=3, server_script=Path(__file__)) as fixture:
        yield fixture


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--serve", action="store_true", required=True)
    parser.add_argument("--directory", type=Path, required=True)
    args = parser.parse_args()
    asyncio.run(serve(args.directory))
