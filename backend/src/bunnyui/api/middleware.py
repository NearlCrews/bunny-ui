"""Bounded request input, strict host checking, and private response headers."""

import asyncio
import ipaddress
import re
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from bunnyui.api.errors import private_headers, problem
from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

MAX_BODY = 32 * 1024
BODY_SECONDS = 15.0
# The key in the state of a request, where its one allowed origin is.
ORIGIN = "origin"
# One device of a tailnet, such as bunnyui.tail1234.ts.net.
_TAILNET_HOST = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.){2}ts\.net")
# Every address that Tailscale gives to a device is in one of these ranges.
_TAILNET = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))


class _TooLarge(Exception):
    pass


async def _body(receive: Receive) -> bytes | None:
    """Read the complete body, or return `None` when the client left."""
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            return None
        chunk = message.get("body", b"")
        if len(body) + len(chunk) > MAX_BODY:
            raise _TooLarge
        body.extend(chunk)
        if not message.get("more_body", False):
            return bytes(body)


def _accept_published(scope: Scope, request: Request) -> bool:
    """Read what the publisher says about a browser on the tailnet.

    The publisher ends the encryption, and passes on only its own name. It replaces every
    forwarded address of the browser with the one that Tailscale reports.
    """
    hosts = request.headers.getlist("host")
    addresses = request.headers.getlist("x-forwarded-for")
    if len(hosts) != 1 or len(addresses) != 1 or not _TAILNET_HOST.fullmatch(hosts[0]):
        return False
    try:
        address = ipaddress.ip_address(addresses[0])
    except ValueError:
        return False
    if not any(address in network for network in _TAILNET):
        return False
    scope["client"], scope["scheme"] = (str(address), 0), "https"
    scope["state"][ORIGIN] = f"https://{hosts[0]}"
    return True


class RequestBoundary:
    """Decide for each request which host and origin it may name.

    A browser at the address of the installation reaches the TCP port. A browser that opened the
    name on the tailnet reaches the private socket, through the publisher. Each way accepts its
    own origin and never the other one.
    """

    def __init__(self, app: ASGIApp, *, origin: str, web_socket: Path | None = None) -> None:
        self.app = app
        self.origin = origin
        self.host = urlsplit(origin).netloc.lower()
        # Uvicorn names a Unix socket by its path, and a TCP port by an address and a number.
        self.private = None if web_socket is None else (str(web_socket), None)

    def _accept(self, scope: Scope, request: Request) -> bool:
        """Check the host, and note the origin that the request may come from."""
        server = scope.get("server")
        if server is None:
            return False
        if not isinstance(server[1], int):
            # Another Unix socket than the private one has no rules, so it gets no answer.
            return tuple(server) == self.private and _accept_published(scope, request)
        scope["state"][ORIGIN] = self.origin
        return request.headers.get("host", "").lower() == self.host

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        scope.setdefault("state", {})["request_id"] = str(uuid4())
        request = Request(scope)
        if not self._accept(scope, request):
            await problem(request, 400, "host_denied")(scope, receive, send)
            return
        # Buffer at most one bounded body before routing. Streaming responses stay streaming.
        try:
            async with asyncio.timeout(BODY_SECONDS):
                body = await _body(receive)
        except TimeoutError:
            await problem(request, 408, "request_timeout")(scope, receive, send)
            return
        except _TooLarge:
            await problem(request, 413, "request_too_large")(scope, receive, send)
            return
        if body is None:
            return
        delivered = False

        async def bounded_receive() -> Message:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        async def private_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).update(private_headers(scope["state"]["request_id"]))
            await send(message)

        await self.app(scope, bounded_receive, private_send)
