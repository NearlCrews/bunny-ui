"""Serial boot console data stays bounded without relaxing TCP framing."""

import asyncio
import os
import pty
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui_meshtastic_direct.framing import MAX_PAYLOAD, frame
from bunnyui_meshtastic_direct.transport import (
    RadioTransportError,
    StreamRadioLink,
    open_link,
)


class BootConsole:
    def __init__(self, wire: bytes) -> None:
        self.wire = wire
        self.closed = False

    async def receive(self) -> bytes:
        result, self.wire = self.wire[:512], self.wire[512:]
        return result

    async def send(self, _payload: bytes) -> None:
        pass

    async def close(self) -> None:
        self.closed = True


@pytest.mark.parametrize("console_size", [11_412, 60_000])
def test_serial_boot_console_before_first_frame(console_size: int) -> None:
    async def scenario() -> None:
        stream = BootConsole(b"x" * console_size + frame(b"fictional-configuration"))
        settings = DirectSettings("Serial boot", "fictional", "serial", "/dev/fake", "!00000001")

        async def serial(_settings: DirectSettings) -> BootConsole:
            return stream

        with patch("bunnyui_meshtastic_direct.transport._serial_stream", serial):
            async with open_link(settings) as link:
                assert await link.read() == b"fictional-configuration"
        assert stream.closed

    asyncio.run(scenario())


def test_serial_console_budget_remains_finite() -> None:
    async def scenario() -> None:
        stream = BootConsole(b"x" * 65_536 + frame(b"unreachable"))
        settings = DirectSettings("Serial boot", "fictional", "serial", "/dev/fake", "!00000001")

        async def serial(_settings: DirectSettings) -> BootConsole:
            return stream

        with (
            patch("bunnyui_meshtastic_direct.transport._serial_stream", serial),
            pytest.raises(RadioTransportError, match=r"^invalid_frame$"),
        ):
            async with open_link(settings) as link:
                await link.read()
        assert stream.closed

    asyncio.run(scenario())


def test_serial_console_after_a_false_frame_does_not_abort_startup() -> None:
    async def scenario() -> None:
        false_payload = b"\xff\xff\xff\xff"
        stream = BootConsole(frame(false_payload) + b"x" * 11_412 + frame(b"configuration"))
        settings = DirectSettings("Serial boot", "fictional", "serial", "/dev/fake", "!00000001")

        async def serial(_settings: DirectSettings) -> BootConsole:
            return stream

        with patch("bunnyui_meshtastic_direct.transport._serial_stream", serial):
            async with open_link(settings) as link:
                assert await link.read() == false_payload
                assert await link.read() == b"configuration"
        assert stream.closed

    asyncio.run(scenario())


def test_serial_noise_budget_after_an_apparent_frame_remains_finite() -> None:
    async def scenario() -> None:
        false_payload = b"\xff\xff\xff\xff"
        stream = BootConsole(frame(false_payload) + b"x" * 65_536 + frame(b"unreachable"))
        settings = DirectSettings("Serial boot", "fictional", "serial", "/dev/fake", "!00000001")

        async def serial(_settings: DirectSettings) -> BootConsole:
            return stream

        with patch("bunnyui_meshtastic_direct.transport._serial_stream", serial):
            async with open_link(settings) as link:
                assert await link.read() == false_payload
                with pytest.raises(RadioTransportError, match=r"^invalid_frame$"):
                    await link.read()
        assert stream.closed

    asyncio.run(scenario())


@pytest.mark.parametrize("console_size", [11_412, 40_000])
def test_serial_boot_console_through_an_owned_pseudo_terminal(console_size: int) -> None:
    async def scenario(master: int, endpoint: str) -> None:
        payload = b"fictional-configuration"
        settings = DirectSettings("Serial boot", "fictional", "serial", endpoint, "!00000001")
        peak = 0

        async def feed(link: StreamRadioLink) -> None:
            nonlocal peak
            remaining = memoryview(b"x" * console_size + frame(payload))
            while remaining:
                try:
                    count = os.write(master, remaining)
                except BlockingIOError:
                    count = 0
                remaining = remaining[count:]
                # Let the reader drain the terminal, then sample what it retained.
                await asyncio.sleep(0 if count else 0.001)
                peak = max(peak, link.decoder.buffered_bytes)

        async with asyncio.timeout(10), open_link(settings) as link:
            assert isinstance(link, StreamRadioLink)
            # Opening the link has already selected raw mode, so nothing echoes.
            feeding = asyncio.create_task(feed(link))
            try:
                assert await link.read() == payload
                await feeding
            finally:
                feeding.cancel()
                await asyncio.gather(feeding, return_exceptions=True)
            assert peak <= MAX_PAYLOAD + 4
            assert link.decoder.errors == console_size
            assert link.decoder.buffered_bytes == 0 and not link.pending

    master, slave = pty.openpty()
    try:
        os.set_blocking(master, False)
        asyncio.run(scenario(master, os.ttyname(slave)))
    finally:
        os.close(master)
        os.close(slave)


def test_tcp_noise_after_a_frame_fails_without_waiting_for_more_bytes() -> None:
    async def scenario() -> None:
        release = asyncio.Event()

        async def send_noise(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                writer.write(frame(b"ok") + b"x" * 64)
                await writer.drain()
                # Stay connected and silent, so EOF cannot stand in for the budget.
                await release.wait()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(send_noise, "127.0.0.1", 0) as server:
            settings = DirectSettings(
                "TCP framing",
                "fictional",
                "tcp",
                "127.0.0.1",
                "!00000001",
                port=server.sockets[0].getsockname()[1],
            )
            try:
                async with asyncio.timeout(5), open_link(settings) as link:
                    assert await link.read() == b"ok"
                    with pytest.raises(RadioTransportError, match=r"^invalid_frame$"):
                        await link.read()
            finally:
                release.set()

    asyncio.run(scenario())


def test_tcp_keeps_its_existing_startup_noise_budget() -> None:
    async def scenario() -> None:
        async def send_boot(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                writer.write(b"x" * 4096 + frame(b"unreachable"))
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(send_boot, "127.0.0.1", 0) as server:
            settings = DirectSettings(
                "TCP framing",
                "fictional",
                "tcp",
                "127.0.0.1",
                "!00000001",
                port=server.sockets[0].getsockname()[1],
            )
            with pytest.raises(RadioTransportError, match=r"^invalid_frame$"):
                async with open_link(settings) as link:
                    await link.read()

    asyncio.run(scenario())
