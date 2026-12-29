"""Blocked closes, backend timeouts, and late framing errors on owned descriptors."""

import asyncio
import errno
import gc
import socket
import threading
import weakref
from collections import deque
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext, suppress
from typing import Any
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui_meshtastic_direct.framing import frame
from bunnyui_meshtastic_direct.transport import (
    RadioTransportError,
    StreamRadioLink,
    _SerialStream,  # pyright: ignore[reportPrivateUsage]
    open_link,
)


class BlockedPort:
    """Own one end of a socket pair. Its close blocks until the test releases it."""

    def __init__(self) -> None:
        self.owned, self.peer = socket.socketpair()
        self.owned.setblocking(False)
        self.fd = self.owned.fileno()
        self.calls = 0
        self.entered = threading.Event()
        self.release = threading.Event()
        self.finished = threading.Event()

    def fileno(self) -> int:
        return self.fd

    def close(self) -> None:
        self.calls += 1
        self.entered.set()
        # Bounded so that a failing test cannot hang the executor shutdown.
        self.release.wait(5)
        self.owned.close()
        self.finished.set()

    def fill(self) -> None:
        """Make the owned end unwritable."""
        with suppress(BlockingIOError):
            while True:
                self.owned.send(b"x" * 65_536)

    def peer_sees_close(self) -> bool:
        """Ask the kernel. The peer reads EOF only once no descriptor holds the owned end."""
        try:
            return self.peer.recv(1, socket.MSG_DONTWAIT) == b""
        except BlockingIOError:
            return False

    def dispose(self) -> None:
        self.release.set()
        self.peer.close()
        if not self.calls:
            self.owned.close()


class FailingPort(BlockedPort):
    """Free the descriptor, then report an error, as Linux close(2) does for EIO."""

    def close(self) -> None:
        super().close()
        raise OSError(errno.EIO, "fictional")


class ScriptedStream:
    """Return each chunk, then raise the given error or stay silent forever."""

    def __init__(self, *chunks: bytes, error: Exception | None = None) -> None:
        self.chunks = deque(chunks)
        self.error = error
        self.receives = 0
        self.closes = 0

    async def receive(self) -> bytes:
        self.receives += 1
        if self.chunks:
            return self.chunks.popleft()
        if self.error is not None:
            raise self.error
        await asyncio.Event().wait()
        return b""

    async def send(self, payload: bytes) -> None:
        if self.error is not None:
            raise self.error

    async def close(self) -> None:
        self.closes += 1


async def until_set(event: threading.Event) -> None:
    async with asyncio.timeout(2):
        while not event.is_set():
            await asyncio.sleep(0.001)


async def until_waiting(stream: _SerialStream) -> None:
    async with asyncio.timeout(2):
        while not stream.waiters:
            await asyncio.sleep(0)


async def until_collected(future: weakref.ref[asyncio.Future[None]]) -> None:
    """A future reports an unread exception only when it is destroyed.

    One collection can take a second in a process that ran thousands of tests.
    """
    async with asyncio.timeout(20):
        while future() is not None:
            gc.collect()
            await asyncio.sleep(0.001)


def run_captured(
    scenario: Callable[[], Awaitable[None]],
) -> list[tuple[str, BaseException | None]]:
    """Return what reached the loop exception handler, including during loop shutdown."""
    reports: list[tuple[str, BaseException | None]] = []

    def record(_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        # Keeping the whole context would keep the reported future alive.
        reports.append((str(context["message"]), context.get("exception")))

    async def main() -> None:
        asyncio.get_running_loop().set_exception_handler(record)
        async with asyncio.timeout(30):
            await scenario()

    # run() also joins the executor. BlockedPort bounds how long its worker can block.
    asyncio.run(main())
    return reports


def test_blocked_serial_close_keeps_the_loop_running_and_times_out() -> None:
    async def scenario() -> None:
        port = BlockedPort()
        stream = _SerialStream(port)
        link = StreamRadioLink(stream, 0.1)
        ticks = 0

        async def tick() -> None:
            nonlocal ticks
            while True:
                ticks += 1
                await asyncio.sleep(0.001)

        ticker = asyncio.create_task(tick())
        try:
            reading = asyncio.create_task(link.read())
            await until_waiting(stream)
            before = ticks
            await link.close()
            assert ticks - before >= 3
            assert port.entered.is_set() and not port.finished.is_set()
            with pytest.raises(RadioTransportError, match=r"^closed$"):
                await reading
            # Only the close timed out. The pending read was woken instead.
            assert link.health.timeouts == 1
            assert not stream.waiters
            assert not asyncio.get_running_loop().remove_reader(port.fd)

            port.release.set()
            await until_set(port.finished)
            await stream.close()
            await link.close()
            assert port.calls == 1
            assert link.health.timeouts == 1
        finally:
            port.dispose()
            ticker.cancel()
            await asyncio.gather(ticker, return_exceptions=True)

    asyncio.run(scenario())


@pytest.mark.parametrize("writing", [False, True])
def test_woken_operation_keeps_a_new_registration_on_its_old_descriptor(writing: bool) -> None:
    async def scenario() -> None:
        port = BlockedPort()
        stream = _SerialStream(port)
        loop = asyncio.get_running_loop()
        add = loop.add_writer if writing else loop.add_reader
        remove = loop.remove_writer if writing else loop.remove_reader

        async def pending_operation() -> None:
            if writing:
                await stream.send(b"fictional")
            else:
                await stream.receive()

        try:
            if writing:
                port.fill()
            pending = asyncio.create_task(pending_operation())
            await until_waiting(stream)
            closing = asyncio.create_task(stream.close())
            # This runs after close() starts but before the woken operation resumes.
            # It stands in for another file that was given the same fd number.
            loop.call_soon(add, port.fd, lambda: None)
            with pytest.raises(RadioTransportError, match=r"^closed$"):
                await pending
            assert remove(port.fd)
            port.release.set()
            await closing
            assert port.calls == 1
        finally:
            port.dispose()

    asyncio.run(scenario())


def test_close_queued_behind_busy_workers_still_runs_after_its_timeout() -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        loop.set_default_executor(ThreadPoolExecutor(max_workers=1))
        port = BlockedPort()
        port.release.set()
        busy = threading.Event()
        try:
            worker = loop.run_in_executor(None, busy.wait, 5)
            link = StreamRadioLink(_SerialStream(port), 0.03)
            await link.close()
            assert link.health.timeouts == 1 and port.calls == 0
            busy.set()
            await worker
            await until_set(port.finished)
            assert port.calls == 1
        finally:
            busy.set()
            port.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("observed", [True, False])
def test_close_error_after_the_caller_timed_out_is_consumed(observed: bool) -> None:
    """The unobserved case is a control: it proves a lost error would be captured."""

    def ignore(_done: object) -> None:
        pass

    async def fail_after_timeout(port: FailingPort) -> weakref.ref[asyncio.Future[None]]:
        # Returning drops every strong reference to the link, stream, and future.
        stream = _SerialStream(port)
        link = StreamRadioLink(stream, 0.05)
        await link.close()
        assert link.health.timeouts == 1
        await until_set(port.entered)
        closing = stream.closing
        assert closing is not None and not closing.done()
        assert not port.peer_sees_close()

        port.release.set()
        # Neither wait() nor repr() reads the result, so neither can hide a lost error.
        await asyncio.wait((closing,), timeout=2)
        assert "exception=OSError" in repr(closing)
        return weakref.ref(closing)

    async def scenario() -> None:
        port = FailingPort()
        try:
            with (
                nullcontext()
                if observed
                else patch("bunnyui_radio_io.streams.observe_late_failure", ignore)
            ):
                future = await fail_after_timeout(port)
            await until_collected(future)
            assert port.peer_sees_close()
            assert port.calls == 1
            assert asyncio.all_tasks() == {asyncio.current_task()}
        finally:
            port.dispose()

    reports = run_captured(scenario)
    if observed:
        assert reports == []
    else:
        ((message, error),) = reports
        assert "never retrieved" in message
        assert isinstance(error, OSError) and error.errno == errno.EIO


def test_cancelled_close_caller_finishes_bounded_cleanup_then_reraises() -> None:
    async def scenario() -> None:
        port = BlockedPort()
        stream = _SerialStream(port)
        link = StreamRadioLink(stream, 0.5)
        caller = asyncio.create_task(link.close())
        try:
            await until_set(port.entered)
            closing = stream.closing
            assert closing is not None
            # A second cancellation must not cut the cleanup short either.
            for _ in range(2):
                assert caller.cancel()
                for _ in range(5):
                    await asyncio.sleep(0)
                assert not caller.done()

            await asyncio.wait((caller,), timeout=2)
            assert caller.cancelled()
            # The cleanup reached its own deadline, and the close is still blocked.
            assert link.health.timeouts == 1
            assert not closing.done() and not port.peer_sees_close()

            port.release.set()
            await asyncio.wait((closing,), timeout=2)
            assert closing.done() and not closing.cancelled()
            assert closing.exception() is None
            assert port.peer_sees_close()
            await link.close()
            await stream.close()
            assert port.calls == 1
            assert asyncio.all_tasks() == {asyncio.current_task()}
        finally:
            port.dispose()
            caller.cancel()
            await asyncio.wait((caller,), timeout=3)

    assert run_captured(scenario) == []


def test_backend_read_timeout_is_a_failure_and_not_an_idle_radio() -> None:
    async def scenario() -> None:
        stream = ScriptedStream(error=TimeoutError(errno.ETIMEDOUT, "fictional"))
        link = StreamRadioLink(stream, 1)
        with pytest.raises(RadioTransportError, match=r"^read_failed$") as caught:
            await link.read()
        assert caught.value.__suppress_context__
        assert link.health.timeouts == 0

    asyncio.run(scenario())


def test_backend_write_timeout_is_a_failure_and_closes_the_link() -> None:
    async def scenario() -> None:
        stream = ScriptedStream(error=TimeoutError(errno.ETIMEDOUT, "fictional"))
        link = StreamRadioLink(stream, 1)
        with pytest.raises(RadioTransportError, match=r"^write_failed$"):
            await link.write(b"safe-handshake")
        assert link.health.timeouts == 0
        assert link.closed and stream.closes == 1

    asyncio.run(scenario())


def test_kernel_connect_timeout_is_a_connect_failure() -> None:
    async def refused(*_args: object) -> None:
        raise TimeoutError(errno.ETIMEDOUT, "fictional")

    async def scenario() -> None:
        settings = DirectSettings(
            "Fictional gateway", "fictional", "tcp", "127.0.0.1", "!00000001", port=4403
        )
        with (
            patch("asyncio.open_connection", refused),
            pytest.raises(RadioTransportError, match=r"^connect_failed$"),
        ):
            async with open_link(settings):
                raise AssertionError("A failed connect must not yield a link")

    asyncio.run(scenario())


def test_idle_deadline_and_cancellation_keep_their_meaning() -> None:
    async def scenario() -> None:
        link = StreamRadioLink(ScriptedStream(), 0.02)
        with pytest.raises(RadioTransportError, match=r"^read_timeout$"):
            await link.read()
        assert link.health.timeouts == 1 and not link.closed

        stream = ScriptedStream()
        link = StreamRadioLink(stream, 5)
        reading = asyncio.create_task(link.read())
        async with asyncio.timeout(1):
            while not stream.receives:
                await asyncio.sleep(0)
        reading.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reading
        assert link.health.timeouts == 0

    asyncio.run(scenario())


def test_valid_frame_survives_later_noise_at_every_chunk_boundary() -> None:
    wire = frame(b"valid") + b"x" * 64
    splits = [[wire], [bytes([value]) for value in wire]]
    splits += [[wire[:boundary], wire[boundary:]] for boundary in range(1, len(wire))]

    async def scenario() -> None:
        for chunks in splits:
            # The peer sends nothing more, so waiting again would be read_timeout.
            stream = ScriptedStream(*chunks)
            link = StreamRadioLink(stream, 0.5)
            assert await link.read() == b"valid"
            for _ in range(2):
                with pytest.raises(RadioTransportError, match=r"^invalid_frame$"):
                    await link.read()
            assert stream.receives == len(chunks)
            assert not link.pending and link.decoder.buffered_bytes == 0
            assert link.health.timeouts == 0

    asyncio.run(scenario())


def test_repeated_read_after_clean_eof_stays_disconnected() -> None:
    async def scenario() -> None:
        link = StreamRadioLink(ScriptedStream(frame(b"last"), b"", b""), 0.5)
        assert await link.read() == b"last"
        for _ in range(2):
            with pytest.raises(RadioTransportError, match=r"^disconnected$"):
                await link.read()

    asyncio.run(scenario())
