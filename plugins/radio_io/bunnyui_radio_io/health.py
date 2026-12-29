"""Deadlines, finite failures, and one bounded cleanup for a single radio link."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from typing import Literal

from .errors import ErrorCode, RadioTransportError

CLOSE_SECONDS = 2

OperationKind = Literal["connect", "read", "write", "close"]
_FAILED: dict[OperationKind, ErrorCode] = {
    "connect": "connect_failed",
    "read": "read_failed",
    "write": "write_failed",
    "close": "close_failed",
}
_TIMEOUT: dict[OperationKind, ErrorCode] = {
    "connect": "connect_timeout",
    "read": "read_timeout",
    "write": "write_timeout",
    "close": "close_timeout",
}


@dataclass(frozen=True)
class LinkHealth:
    slow_operations: int = 0
    timeouts: int = 0
    last_operation_seconds: float | None = None
    # Complete received records that nobody can read anymore: those discarded because the
    # reader fell behind, and those still queued when the link closed. Partial bytes have
    # no known count. A link that queues no records never raises this above zero.
    dropped_frames: int = 0


class LinkOperations:
    """Run one link's operations under a deadline, and close that link once."""

    def __init__(self, timeout: float) -> None:
        self.timeout = timeout
        self._health = LinkHealth()
        self._close_task: asyncio.Task[None] | None = None

    @property
    def health(self) -> LinkHealth:
        return self._health

    async def operation[T](
        self,
        operation: Callable[[], Awaitable[T]],
        kind: OperationKind,
        *,
        measure_slow: bool = True,
        maximum_seconds: float | None = None,
    ) -> T:
        started = asyncio.get_running_loop().time()
        timed_out = False
        deadline = asyncio.timeout(
            self.timeout if maximum_seconds is None else min(self.timeout, maximum_seconds)
        )
        try:
            async with deadline:
                return await operation()
        except TimeoutError:
            # A backend or kernel ETIMEDOUT is also a TimeoutError, but it means the
            # connection failed. Only this operation's own deadline is a timeout.
            timed_out = deadline.expired()
            raise RadioTransportError(_TIMEOUT[kind] if timed_out else _FAILED[kind]) from None
        except RadioTransportError:
            raise
        except Exception:
            # Backend error messages can contain private endpoints or payloads.
            raise RadioTransportError(_FAILED[kind]) from None
        finally:
            elapsed = asyncio.get_running_loop().time() - started
            self._health = replace(
                self._health,
                last_operation_seconds=elapsed,
                slow_operations=self._health.slow_operations
                + (measure_slow and elapsed >= min(1, self.timeout / 2)),
                timeouts=self._health.timeouts + timed_out,
            )

    async def cleanup(self, operation: Callable[[], Awaitable[None]]) -> None:
        """Close once, within two seconds, even when the caller is being canceled."""
        if self._close_task is None:
            self._close_task = asyncio.create_task(
                self.operation(operation, "close", maximum_seconds=CLOSE_SECONDS)
            )
        cancelled = False
        while not self._close_task.done():
            try:
                await asyncio.shield(self._close_task)
            except asyncio.CancelledError:
                cancelled = True
            except RadioTransportError:
                break
        with contextlib.suppress(RadioTransportError):
            self._close_task.result()
        if cancelled:
            raise asyncio.CancelledError
