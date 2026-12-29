"""Resumable bounded event delivery, with live credential revalidation."""

import asyncio
import json
from collections import Counter
from collections.abc import AsyncIterator, Generator
from contextlib import contextmanager

from anyio import to_thread
from bunnyui.api.context import Context
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.observations import Cursor
from fastapi import Request
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

# A stream reads the database twice each half second, in the worker threads that serve every
# other route. A browser shares one stream among its tabs.
MAX_STREAMS_PER_PRINCIPAL = 8
MAX_STREAMS = 64
RETRY_SECONDS = 30


class OpenStreams:
    """The streams that run now. Only the event loop changes the counts, so no lock is needed."""

    def __init__(self) -> None:
        self.counts: Counter[str] = Counter()

    @contextmanager
    def place(self, principal: Principal) -> Generator[None]:
        key = f"{principal.kind}:{principal.id}"
        if self.counts[key] >= MAX_STREAMS_PER_PRINCIPAL or self.counts.total() >= MAX_STREAMS:
            raise AuthError("too_many_streams", 429, retry_after=RETRY_SECONDS)
        self.counts[key] += 1
        try:
            yield
        finally:
            self.counts[key] -= 1
            if not self.counts[key]:
                del self.counts[key]


class EventStream(StreamingResponse):
    """Hold a place only while the response runs, so a lost connection cannot keep one."""

    def __init__(self, streams: OpenStreams, principal: Principal, body: AsyncIterator[str]):
        super().__init__(
            body,
            media_type="text/event-stream",
            headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"},
        )
        self._place = streams.place(principal)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        with self._place:
            await super().__call__(scope, receive, send)


def frame(kind: str, data: object, cursor: str | None = None) -> str:
    prefix = f"id: {cursor}\n" if cursor else ""
    return f"{prefix}event: {kind}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


async def stream(
    context: Context, principal: Principal, initial: str, request: Request
) -> AsyncIterator[str]:
    cursor = initial
    ticks = 0
    while not await request.is_disconnected():
        try:
            await to_thread.run_sync(context.auth.revalidate, principal)
        except AuthError:
            yield frame("session_expired", {"code": "authentication_required"})
            return
        batch = await to_thread.run_sync(
            context.observations.events_after, cursor, principal.permissions
        )
        if batch.resync:
            yield frame("resync", {"reason": batch.reason})
            return
        for event in batch.events:
            yield frame(
                event.kind,
                {
                    "id": event.cursor,
                    "type": event.kind,
                    "schema_version": 1,
                    "occurred_at": event.occurred_at.isoformat(),
                    "data": event.payload,
                },
                event.cursor,
            )
        if batch.cursor != cursor and (not batch.events or batch.events[-1].cursor != batch.cursor):
            # Advance over permission-filtered rows without disclosing their bodies or kinds.
            yield f"id: {batch.cursor}\n\n"
        cursor = batch.cursor
        ticks += 1
        if ticks % 15 == 0:
            yield ": keepalive\n\n"
        await asyncio.sleep(0.5)


def response(
    context: Context,
    streams: OpenStreams,
    principal: Principal,
    request: Request,
    initial: str | None,
) -> StreamingResponse:
    Cursor.parse(initial or "")
    assert initial is not None
    return EventStream(streams, principal, stream(context, principal, initial, request))
