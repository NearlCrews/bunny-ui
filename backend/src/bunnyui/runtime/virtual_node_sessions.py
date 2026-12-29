"""One connected app: framing, bounded queues, and the end of the connection.

A slow or hostile app costs only its own session. Nothing here waits for another app or for
the radio.
"""

import asyncio
import socket
from collections import deque
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from datetime import datetime
from uuid import uuid4

from bunnyui.domain.virtual_nodes import ClientSession
from bunnyui.runtime.publication_header import PublishedConnection
from bunnyui_meshtastic_direct.framing import FrameDecoder, FramingError, frame

READ_CHUNK = 4096
WRITE_CHUNK = 32 * 1024
MAX_WAITING = 1000
# From here on, measurements and positions are left out, so that messages still arrive.
MAX_OPTIONAL = 500
MAX_REPLAYS = 4
MAX_REFUSED_FRAMES = 10
# An app sends its first request at once. A silent connection must not keep a place.
FIRST_REQUEST_SECONDS = 60.0
WRITE_SECONDS = 30.0
# Room for the burst of requests after a connection, then about a request each 0.2 s.
REQUEST_BURST = 200
REQUESTS_PER_SECOND = 5.0
KEEPALIVE = (
    (socket.SO_KEEPALIVE, socket.SOL_SOCKET, 1),
    (socket.TCP_KEEPIDLE, socket.IPPROTO_TCP, 60),
    (socket.TCP_KEEPINTVL, socket.IPPROTO_TCP, 15),
    (socket.TCP_KEEPCNT, socket.IPPROTO_TCP, 4),
    # Probes stop while data is unacknowledged. A phone that left the network must not keep
    # its place, and its answers, for the 15 minutes that the system would wait.
    (socket.TCP_USER_TIMEOUT, socket.IPPROTO_TCP, 120_000),
)


class AppSession:
    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        connected_at: datetime,
        on_request: Callable[[AppSession, bytes], Awaitable[None]],
        published: PublishedConnection | None = None,
    ) -> None:
        self._reader, self._writer, self._on_request = reader, writer, on_request
        self.id = uuid4().hex
        # The publisher's own connection says nothing about the app, so its header does.
        self.publication_id = published.publication_id if published is not None else None
        self.host = (
            published.address
            if published is not None
            else str(writer.get_extra_info("peername")[0])
        )
        self.connected_at = connected_at
        # The app has the node list, so it can place a packet. Nothing live is sent earlier.
        self.live = False
        self.request_seen = False
        self.unreadable = 0
        # What this app was already told once.
        self.told: set[str] = set()
        self._replays: deque[Iterator[bytes]] = deque()
        self._waiting: deque[bytes] = deque()
        self._ready = asyncio.Event()
        self._closing = asyncio.Event()

    @property
    def closed(self) -> bool:
        return self._closing.is_set()

    def view(self) -> ClientSession:
        return ClientSession(self.id, self.host, self.connected_at, self.live)

    def send(self, body: bytes, *, optional: bool = False) -> None:
        if self.closed or (optional and len(self._waiting) >= MAX_OPTIONAL):
            return
        if len(self._waiting) >= MAX_WAITING:
            self.close()
            return
        self._waiting.append(body)
        self._ready.set()

    def replay(self, bodies: tuple[bytes, ...]) -> None:
        """Send a whole configuration before anything that waits or arrives later."""
        if len(self._replays) >= MAX_REPLAYS:
            self.close()
            return
        self._replays.append(iter(bodies))
        self._ready.set()

    def close(self) -> None:
        self._closing.set()

    async def run(self) -> None:
        connection: socket.socket = self._writer.get_extra_info("socket")
        # The publisher watches its own connection to the app, and then closes this one.
        if connection.family != socket.AF_UNIX:
            for option, level, value in KEEPALIVE:
                connection.setsockopt(level, option, value)
        tasks = [
            asyncio.create_task(work)
            for work in (self._read(), self._write(), self._closing.wait())
        ]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            self.close()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            self._writer.close()
            with suppress(OSError, TimeoutError):
                async with asyncio.timeout(1):
                    await self._writer.wait_closed()
            # An app that stopped reading would otherwise keep the connection and its data.
            self._writer.transport.abort()

    async def _read(self) -> None:
        decoder = FrameDecoder(startup_errors=64)
        clock = asyncio.get_running_loop().time
        allowance, counted_at = float(REQUEST_BURST), clock()
        deadline = counted_at + FIRST_REQUEST_SECONDS
        with suppress(OSError, FramingError, TimeoutError):
            async with asyncio.timeout_at(deadline) as timer:
                while True:
                    chunk = await self._reader.read(READ_CHUNK)
                    if not chunk:
                        return
                    for payload in decoder.feed(chunk):
                        now = clock()
                        allowance = min(
                            REQUEST_BURST, allowance + (now - counted_at) * REQUESTS_PER_SECOND
                        )
                        counted_at = now
                        if allowance < 1:
                            # Leave the rest in the network buffers of the app itself.
                            await asyncio.sleep((1 - allowance) / REQUESTS_PER_SECOND)
                        allowance -= 1
                        await self._on_request(self, payload)
                        if self.request_seen and timer.when() is not None:
                            timer.reschedule(None)
                        if self.unreadable >= MAX_REFUSED_FRAMES:
                            return
                    if decoder.closed:
                        return

    def _next(self) -> bytes | None:
        while self._replays:
            body = next(self._replays[0], None)
            if body is not None:
                return body
            self._replays.popleft()
        return self._waiting.popleft() if self._waiting else None

    async def _write(self) -> None:
        with suppress(OSError, TimeoutError):
            while True:
                await self._ready.wait()
                self._ready.clear()
                chunk = bytearray()
                while (body := self._next()) is not None:
                    # No radio sends a longer message, and no app could read one.
                    with suppress(FramingError):
                        chunk += frame(body)
                    if len(chunk) >= WRITE_CHUNK:
                        await self._flush(chunk)
                await self._flush(chunk)

    async def _flush(self, chunk: bytearray) -> None:
        self._writer.write(bytes(chunk))
        chunk.clear()
        async with asyncio.timeout(WRITE_SECONDS):
            await self._writer.drain()
