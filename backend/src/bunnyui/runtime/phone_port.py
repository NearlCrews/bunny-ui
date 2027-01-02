"""Forward the port for phone apps to the connectors. This process has no data and no secrets.

Docker does not start a container whose published address is missing, such as after the router
gave this computer another one. With a container of its own for the port, only phones then wait,
and the radios still work.
"""

import asyncio
import os
import signal
import sys
from contextlib import suppress

CONNECTORS = "connectors"
CONNECT_SECONDS = 10
CLOSE_SECONDS = 1
# A virtual node accepts fewer apps than this. The limit only bounds the memory.
MAX_CONNECTIONS = 64
CHUNK = 65536


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(CHUNK):
        writer.write(data)
        await writer.drain()


async def _wait_closed(writer: asyncio.StreamWriter) -> None:
    try:
        await writer.wait_closed()
    except OSError, asyncio.CancelledError:
        writer.transport.abort()
        raise


async def open_port(
    host: str, port: int, *, listen_host: str = "0.0.0.0", listen_port: int | None = None
) -> asyncio.Server:
    """Listen for apps, and connect each one to the same port of the host."""
    connections: set[asyncio.StreamWriter] = set()

    async def forward(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if len(connections) >= MAX_CONNECTIONS:
            writer.close()
            return
        connections.add(writer)
        upstream: asyncio.StreamWriter | None = None
        try:
            async with asyncio.timeout(CONNECT_SECONDS):
                source, upstream = await asyncio.open_connection(host, port)
            # An app has no use for half a connection, so the first end closes both.
            copies = [
                asyncio.create_task(_copy(reader, upstream)),
                asyncio.create_task(_copy(source, writer)),
            ]
            try:
                await asyncio.wait(copies, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for copy in copies:
                    copy.cancel()
                await asyncio.gather(*copies, return_exceptions=True)
        except OSError:
            # Nothing listens there while no phone connection is on.
            return
        finally:
            sides = (writer,) if upstream is None else (writer, upstream)
            for side in sides:
                side.close()
            try:
                async with asyncio.timeout(CLOSE_SECONDS):
                    await asyncio.gather(*map(_wait_closed, sides), return_exceptions=True)
            except TimeoutError:
                pass
            finally:
                connections.discard(writer)

    return await asyncio.start_server(
        forward, listen_host, port if listen_port is None else listen_port
    )


async def _serve(port: int) -> None:
    stop = asyncio.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(signum, stop.set)
    server = await open_port(CONNECTORS, port)
    await stop.wait()
    server.close()


def main() -> int:
    with suppress(ValueError):
        port = int(os.environ.get("BUNNY_UI_VIRTUAL_NODE_PORT", "4403"))
        if 1 <= port <= 65535:
            asyncio.run(_serve(port))
            return 0
    print("The port for phone apps must be between 1 and 65535.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
