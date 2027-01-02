import asyncio
from unittest.mock import AsyncMock, Mock

import pytest
from bunnyui.runtime import phone_port


def port_of(server: asyncio.Server) -> int:
    return int(server.sockets[0].getsockname()[1])


def test_an_app_and_its_radio_connection_open_and_close_together() -> None:
    async def scenario() -> None:
        ended = asyncio.Event()

        async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            while data := await reader.read(100):
                if data == b"close":
                    break
                writer.write(data.upper())
            ended.set()
            writer.close()

        connectors = await asyncio.start_server(echo, "127.0.0.1", 0)
        port = await phone_port.open_port(
            "127.0.0.1", port_of(connectors), listen_host="127.0.0.1", listen_port=0
        )
        async with asyncio.timeout(10):
            reader, writer = await asyncio.open_connection("127.0.0.1", port_of(port))
            writer.write(b"hello")
            assert await reader.readexactly(5) == b"HELLO"
            writer.close()
            await ended.wait()
            reader, writer = await asyncio.open_connection("127.0.0.1", port_of(port))
            writer.write(b"close")
            assert await reader.read() == b""
            writer.close()
            # Without a phone connection, nothing listens behind the port.
            connectors.close()
            await connectors.wait_closed()
            reader, writer = await asyncio.open_connection("127.0.0.1", port_of(port))
            assert await reader.read() == b""
            writer.close()
        port.close()

    asyncio.run(scenario())


def test_connections_are_limited(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(phone_port, "MAX_CONNECTIONS", 1)

        async def greet(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            writer.write(b"hello")
            await reader.read()
            writer.close()

        connectors = await asyncio.start_server(greet, "127.0.0.1", 0)
        port = await phone_port.open_port(
            "127.0.0.1", port_of(connectors), listen_host="127.0.0.1", listen_port=0
        )
        async with asyncio.timeout(10):
            first, first_writer = await asyncio.open_connection("127.0.0.1", port_of(port))
            assert await first.readexactly(5) == b"hello"
            second, second_writer = await asyncio.open_connection("127.0.0.1", port_of(port))
            assert await second.read() == b""
            second_writer.close()
            first_writer.close()
        port.close()
        connectors.close()

    asyncio.run(scenario())


def test_a_blocked_writer_keeps_its_slot_until_aborted(monkeypatch: pytest.MonkeyPatch) -> None:
    async def scenario() -> None:
        monkeypatch.setattr(phone_port, "MAX_CONNECTIONS", 1)
        connect = asyncio.open_connection
        source = asyncio.StreamReader()
        blocked, closing, aborted = asyncio.Event(), asyncio.Event(), asyncio.Event()

        async def block_drain() -> None:
            blocked.set()
            await asyncio.Event().wait()

        upstream = Mock(spec=asyncio.StreamWriter)
        upstream.drain.side_effect = block_drain
        upstream.close.side_effect = closing.set
        upstream.wait_closed.side_effect = asyncio.Event().wait
        upstream.transport.abort.side_effect = aborted.set
        open_upstream = AsyncMock(return_value=(source, upstream))
        monkeypatch.setattr(asyncio, "open_connection", open_upstream)
        port = await phone_port.open_port(
            "connectors", 4403, listen_host="127.0.0.1", listen_port=0
        )
        async with port, asyncio.timeout(5):
            reader, writer = await connect("127.0.0.1", port_of(port))
            writer.write(b"hello")
            await blocked.wait()
            source.feed_eof()
            await closing.wait()
            assert await reader.read() == b""
            writer.close()
            second, refused = await connect("127.0.0.1", port_of(port))
            assert await second.read() == b""
            refused.close()
            open_upstream.assert_awaited_once()
            await aborted.wait()
            third, accepted = await connect("127.0.0.1", port_of(port))
            assert await third.read() == b""
            accepted.close()
            assert open_upstream.await_count == 2

    asyncio.run(scenario())


@pytest.mark.parametrize("value", ["0", "65536", "phone"])
def test_an_invalid_port_stops_with_a_reason(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BUNNY_UI_VIRTUAL_NODE_PORT", value)
    assert phone_port.main() == 2
    assert "between 1 and 65535" in capsys.readouterr().err
