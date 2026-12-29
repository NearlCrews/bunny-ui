"""Host access, stream bounds, and deadlines that both protocol adapters share."""

import asyncio
import errno
import os
import pty
import select
import socket
import termios
import tty
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from inspect import getmro
from typing import get_protocol_members
from unittest.mock import patch

import bunnyui_radio_io
import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui_meshcore import transport as meshcore_transport
from bunnyui_meshtastic_direct import transport as direct_transport
from bunnyui_radio_io import bluez
from bunnyui_radio_io.errors import TransportError
from bunnyui_radio_io.health import LinkOperations, OperationKind
from bunnyui_radio_io.streams import MAX_READ_BYTES, SerialStream

type Opener = Callable[
    [RadioTransport, str, int], AbstractAsyncContextManager[direct_transport.RadioLink]
]


def direct_link(
    transport: RadioTransport, endpoint: str, baudrate: int
) -> AbstractAsyncContextManager[direct_transport.RadioLink]:
    return direct_transport.open_link(
        DirectSettings(
            "Fictional radio", "fictional", transport, endpoint, "!11223344", baudrate=baudrate
        )
    )


def meshcore_link(
    transport: RadioTransport, endpoint: str, baudrate: int
) -> AbstractAsyncContextManager[meshcore_transport.MeshCoreLink]:
    return meshcore_transport.open_link(
        MeshCoreSettings(
            "Fictional companion",
            "fictional",
            "companion",
            transport,
            endpoint,
            "a1" * 32,
            baudrate=baudrate,
        )
    )


def test_adapters_import_one_shared_bluetooth_contract_under_their_old_names() -> None:
    assert bunnyui_radio_io.BleClient is direct_transport.BleClient is bluez.BleClient
    assert (
        bunnyui_radio_io.NotifyingBleClient
        is meshcore_transport.BleClient
        is bluez.NotifyingBleClient
    )
    # The readable client extends the common one, and only a polling protocol needs it.
    assert bluez.NotifyingBleClient in getmro(bluez.BleClient)
    common = get_protocol_members(bluez.NotifyingBleClient)
    assert get_protocol_members(bluez.BleClient) - common == {"read_gatt_char"}
    assert common == {
        "is_connected",
        "connect",
        "disconnect",
        "start_notify",
        "write_gatt_char",
    }


@pytest.mark.parametrize(
    ("owner", "contender"),
    [(direct_link, meshcore_link), (meshcore_link, direct_link)],
    ids=["meshtastic-owns", "meshcore-owns"],
)
def test_one_protocol_excludes_the_other_from_a_serial_radio(
    owner: Opener, contender: Opener
) -> None:
    async def scenario(master: int, slave: int) -> None:
        endpoint = os.ttyname(slave)
        async with owner("serial", endpoint, 57600) as link:
            with pytest.raises(TransportError, match=r"^connect_failed$"):
                async with contender("serial", endpoint, 9600):
                    raise AssertionError("A locked port must not yield a link")
            # The refused open must leave the owner's settings and link working.
            assert termios.tcgetattr(slave)[tty.OSPEED] == termios.B57600
            await link.write(b"still-owned")
            assert select.select([master], [], [], 1)[0]
            assert os.read(master, 64).endswith(b"still-owned")
        async with contender("serial", endpoint, 9600):
            assert termios.tcgetattr(slave)[tty.OSPEED] == termios.B9600

    master, slave = pty.openpty()
    try:
        asyncio.run(scenario(master, slave))
    finally:
        os.close(master)
        os.close(slave)


class ClosedWriter:
    def close(self) -> None:
        pass

    async def wait_closed(self) -> None:
        pass


@pytest.mark.parametrize(
    ("opener", "module", "limit"),
    [
        (direct_link, "bunnyui_meshtastic_direct.transport", 516),
        (meshcore_link, "bunnyui_meshcore.transport", 4096),
    ],
    ids=["meshtastic", "meshcore"],
)
@pytest.mark.parametrize(
    ("transport", "endpoint"), [("serial", "/dev/fictional"), ("tcp", "127.0.0.1")]
)
def test_each_adapter_keeps_its_own_read_bound(
    opener: Opener, module: str, limit: int, transport: RadioTransport, endpoint: str
) -> None:
    async def scenario(owned: socket.socket, peer: socket.socket) -> None:
        waiting = b"x" * 8192
        peer.sendall(waiting)
        reader = asyncio.StreamReader()
        reader.feed_data(waiting)

        async def connect(*_args: object) -> tuple[asyncio.StreamReader, ClosedWriter]:
            return reader, ClosedWriter()

        def open_port(_endpoint: str, _baudrate: int) -> socket.socket:
            return owned

        with (
            patch("asyncio.open_connection", connect),
            patch(module + ".open_serial_port", open_port),
        ):
            async with opener(transport, endpoint, 115200) as link:
                assert isinstance(
                    link, direct_transport.StreamRadioLink | meshcore_transport.StreamLink
                )
                assert len(await link.stream.receive()) == limit

    owned, peer = socket.socketpair()
    with owned, peer:
        owned.setblocking(False)
        asyncio.run(scenario(owned, peer))


@pytest.mark.parametrize("max_read", [-1, 0, MAX_READ_BYTES + 1])
def test_a_stream_refuses_an_unbounded_read_size(max_read: int) -> None:
    owned, peer = socket.socketpair()
    with owned, peer, pytest.raises(ValueError):
        # Zero would look like EOF, and a negative TCP read would wait for all input.
        SerialStream(owned, max_read=max_read)


@pytest.mark.parametrize("kind", ["connect", "read", "write", "close"])
def test_only_an_operation_deadline_is_reported_as_a_timeout(kind: OperationKind) -> None:
    async def native() -> None:
        raise TimeoutError(errno.ETIMEDOUT, "fictional-private-endpoint")

    async def stalled() -> None:
        await asyncio.Event().wait()

    async def scenario() -> None:
        operations = LinkOperations(0.02)
        for operation, suffix, timeouts in ((native, "failed", 0), (stalled, "timeout", 1)):
            with pytest.raises(TransportError) as raised:
                await operations.operation(operation, kind)
            assert str(raised.value) == raised.value.code == f"{kind}_{suffix}"
            assert raised.value.__suppress_context__
            assert operations.health.timeouts == timeouts

    asyncio.run(scenario())


def test_concurrent_and_canceled_closes_share_one_two_second_cleanup() -> None:
    calls = 0

    async def stalled() -> None:
        nonlocal calls
        calls += 1
        await asyncio.Event().wait()

    async def scenario() -> None:
        # The link's own timeout is far longer than any cleanup may take.
        operations = LinkOperations(60)
        canceled = asyncio.create_task(operations.cleanup(stalled))
        waiting = asyncio.create_task(operations.cleanup(stalled))
        await asyncio.sleep(0.01)
        for _ in range(2):
            assert canceled.cancel()
            await asyncio.sleep(0.01)
            assert not canceled.done() and not waiting.done()
        async with asyncio.timeout(5):
            await asyncio.wait((canceled, waiting))
        assert canceled.cancelled()
        assert not waiting.cancelled() and waiting.exception() is None
        assert calls == 1 and operations.health.timeouts == 1
        seconds = operations.health.last_operation_seconds
        assert seconds is not None and 1.9 <= seconds < 5

    asyncio.run(scenario())
