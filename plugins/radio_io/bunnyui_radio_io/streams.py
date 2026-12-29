"""Cancelable serial and TCP byte streams. Bytes stay opaque and unframed here."""

import asyncio
import contextlib
import os
from collections.abc import Callable
from typing import Protocol

from .errors import RadioTransportError

MAX_READ_BYTES = 65_536


class ByteStream(Protocol):
    async def receive(self) -> bytes: ...

    async def send(self, payload: bytes) -> None: ...

    async def close(self) -> None: ...


class SerialPort(Protocol):
    def fileno(self) -> int: ...

    def close(self) -> None: ...


def _bounded_read(max_read: int) -> int:
    if not 1 <= max_read <= MAX_READ_BYTES:
        raise ValueError("Stream read size is out of bounds")
    return max_read


def observe_late_failure[T](done: asyncio.Future[T]) -> None:
    """Mark a late failure as seen when nothing is left to read its result."""
    if not done.cancelled():
        done.exception()


class TcpStream:
    def __init__(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, *, max_read: int
    ) -> None:
        self.max_read = _bounded_read(max_read)
        self.reader = reader
        self.writer = writer

    async def receive(self) -> bytes:
        return await self.reader.read(self.max_read)

    async def send(self, payload: bytes) -> None:
        self.writer.write(payload)
        await self.writer.drain()

    async def close(self) -> None:
        self.writer.close()
        await self.writer.wait_closed()


class SerialStream:
    """Nonblocking POSIX fd readiness keeps reads and writes cancelable."""

    def __init__(self, port: SerialPort, *, max_read: int) -> None:
        self.max_read = _bounded_read(max_read)
        self.port = port
        self.fd = port.fileno()
        self.closed = False
        self.closing: asyncio.Future[None] | None = None
        self.waiters: set[asyncio.Future[None]] = set()

    async def _ready(self, *, writing: bool = False) -> None:
        if self.closed:
            raise RadioTransportError("closed")
        loop = asyncio.get_running_loop()
        ready: asyncio.Future[None] = loop.create_future()
        self.waiters.add(ready)

        def wake() -> None:
            if not ready.done():
                ready.set_result(None)

        add = loop.add_writer if writing else loop.add_reader
        remove = loop.remove_writer if writing else loop.remove_reader
        add(self.fd, wake)
        try:
            await ready
            if self.closed:
                raise RadioTransportError("closed")
        finally:
            self.waiters.discard(ready)
            # close() already removed this registration. The fd number may since
            # belong to another file, whose registration must survive.
            if not self.closed:
                remove(self.fd)

    async def receive(self) -> bytes:
        while True:
            await self._ready()
            try:
                return os.read(self.fd, self.max_read)
            except BlockingIOError:
                continue

    async def send(self, payload: bytes) -> None:
        remaining = memoryview(payload)
        while remaining:
            if self.closed:
                raise RadioTransportError("closed")
            try:
                count = os.write(self.fd, remaining)
            except BlockingIOError:
                count = 0
            if count:
                remaining = remaining[count:]
            else:
                await self._ready(writing=True)

    async def close(self) -> None:
        """Start one close in a worker thread, then wait for it.

        A driver can block an OS close, and nothing can forcibly stop it. A caller's
        deadline ends only the wait: the thread can outlive it, and the loop's
        executor shutdown still waits for that thread. The collector process holds
        its source and radio locks until it exits, so a late close does not let
        another collector in.
        """
        if self.closing is None:
            loop = asyncio.get_running_loop()
            self.closed = True
            # Unregister while the fd number is still ours.
            loop.remove_reader(self.fd)
            loop.remove_writer(self.fd)
            for waiter in tuple(self.waiters):
                if not waiter.done():
                    waiter.set_result(None)
            self.closing = loop.run_in_executor(None, self.port.close)
            self.closing.add_done_callback(observe_late_failure)
        # Unlike awaiting asyncio.to_thread directly, wait() never cancels the close.
        # Canceling one still queued behind busy workers would leak the descriptor.
        await asyncio.wait((self.closing,))
        self.closing.result()


async def open_port_in_thread(
    opener: Callable[[str, int], SerialPort], endpoint: str, baudrate: int
) -> SerialPort:
    """Open off the loop, because a driver can stall even a nonblocking open.

    If cancellation wins, close the thread's eventual result instead of leaking a
    late descriptor and its exclusive lock.
    """
    task: asyncio.Task[SerialPort] = asyncio.create_task(
        asyncio.to_thread(opener, endpoint, baudrate)
    )
    try:
        return await asyncio.shield(task)
    except BaseException:

        def close_late(done: asyncio.Task[SerialPort]) -> None:
            if not done.cancelled():
                with contextlib.suppress(Exception):
                    done.result().close()

        task.add_done_callback(close_late)
        raise
