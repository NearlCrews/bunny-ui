"""Bounded request input, strict host checking, and private response headers."""

from urllib.parse import urlsplit
from uuid import uuid4

from bunnyui.api.errors import private_headers, problem
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY = 32 * 1024


class RequestBoundary:
    def __init__(self, app: ASGIApp, *, origin: str) -> None:
        self.app = app
        self.host = urlsplit(origin).netloc.lower()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})["request_id"] = str(uuid4())
        request = Request(scope)
        if request.headers.get("host", "").lower() != self.host:
            await problem(request, 400, "host_denied")(scope, receive, send)
            return
        # Buffer at most one bounded body before routing. Streaming responses stay streaming.
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_BODY:
                await problem(request, 413, "request_too_large")(scope, receive, send)
                return
            body.extend(chunk)
            if not message.get("more_body", False):
                break
        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(private_headers(scope["state"]["request_id"]))
            await send(message)

        await self.app(scope, bounded_receive, private_send)
