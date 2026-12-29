"""Open event streams are bounded, and each one that ends gives its place back."""

import asyncio
from typing import Any

import pytest
from bunnyui.api.events import MAX_STREAMS, MAX_STREAMS_PER_PRINCIPAL, OpenStreams
from bunnyui.domain.auth import AuthError, Principal
from starlette.types import Message, Scope

from backend.tests.api.test_http import Harness, claim, harness, issue

__all__ = ["harness"]


def reader(id: str) -> Principal:
    return Principal(id, "credential", "owner", frozenset({"observe:read"}))


def test_a_principal_and_the_service_each_have_a_ceiling() -> None:
    streams = OpenStreams()
    one = [streams.place(reader("one")) for _ in range(MAX_STREAMS_PER_PRINCIPAL)]
    for place in one:
        place.__enter__()
    with pytest.raises(AuthError) as refused, streams.place(reader("one")):
        raise AssertionError("the ceiling of one principal did not hold")
    assert (refused.value.status, refused.value.code) == (429, "too_many_streams")
    assert refused.value.retry_after
    others = [
        streams.place(reader(f"other-{number}"))
        for number in range(MAX_STREAMS - MAX_STREAMS_PER_PRINCIPAL)
    ]
    for place in others:
        place.__enter__()
    with pytest.raises(AuthError), streams.place(reader("late")):
        raise AssertionError("the ceiling of the service did not hold")
    for place in [*one, *others]:
        place.__exit__(None, None, None)
    with streams.place(reader("one")):
        pass
    assert streams.counts == {}


class OpenStream:
    """One client connection that stays open until it disconnects."""

    def __init__(self, harness: Harness, token: str, cursor: str) -> None:
        self.gone = asyncio.Event()
        self.started = asyncio.Event()
        self.sent: list[Message] = []
        self._requested = False
        scope: Scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/api/v1/events",
            "raw_path": b"/api/v1/events",
            "query_string": f"after={cursor}".encode(),
            "root_path": "",
            "headers": [
                (b"host", b"fixture.invalid"),
                (b"authorization", f"Bearer {token}".encode()),
            ],
            "client": ("192.0.2.1", 1),
            "server": ("fixture.invalid", 443),
        }
        self.task = asyncio.create_task(harness.app(scope, self._receive, self._send))

    async def _receive(self) -> Message:
        if not self._requested:
            self._requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self.gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: Message) -> None:
        self.sent.append(message)
        self.started.set()

    async def answer(self) -> tuple[int, dict[bytes, bytes]]:
        await asyncio.wait_for(self.started.wait(), 5)
        start: Any = self.sent[0]
        return start["status"], dict(start["headers"])

    async def close(self) -> None:
        self.gone.set()
        await asyncio.wait_for(self.task, 5)


@pytest.mark.integration
def test_a_credential_cannot_hold_streams_without_a_limit(harness: Harness) -> None:
    claim(harness)
    first, second = (issue(harness, ["observe:read"])["token"] for _ in range(2))
    cursor = harness.context.observations.snapshot().cursor

    async def check() -> None:
        opened = [OpenStream(harness, first, cursor) for _ in range(MAX_STREAMS_PER_PRINCIPAL)]
        for stream in opened:
            assert (await stream.answer())[0] == 200
        refused = OpenStream(harness, first, cursor)
        status, headers = await refused.answer()
        assert status == 429 and int(headers[b"retry-after"]) > 0
        assert headers[b"content-type"].startswith(b"application/problem+json")
        assert b'"too_many_streams"' in refused.sent[1]["body"]
        await refused.task
        other = OpenStream(harness, second, cursor)
        assert (await other.answer())[0] == 200
        await opened.pop().close()
        again = OpenStream(harness, first, cursor)
        assert (await again.answer())[0] == 200
        for stream in [*opened, other, again]:
            await stream.close()

    asyncio.run(check())
