"""One bounded HTTPS request to a fixed address, for the few hosts that BunnyUI calls."""

import json
import socket
import ssl
import urllib.error
import urllib.request
from contextlib import suppress
from dataclasses import dataclass, field
from http.client import HTTPConnection, HTTPResponse, HTTPSConnection
from threading import Lock, Timer
from time import monotonic
from typing import Any, Self, cast


@dataclass(frozen=True)
class HttpAnswer:
    status: int
    body: bytes = field(repr=False)
    retry_after: str | None = None


class _Deadline:
    """End a complete exchange on time. The limit of a socket starts again with each byte."""

    def __init__(self, seconds: float) -> None:
        self._end = monotonic() + seconds
        self._timer = Timer(seconds, self._expire)
        self._timer.daemon = True
        self._lock, self._expired = Lock(), False
        self._open: list[socket.socket] = []

    def __enter__(self) -> Self:
        self._timer.start()
        return self

    def __exit__(self, *_error: object) -> None:
        self._timer.cancel()
        with self._lock:
            for connection in self._open:
                connection.close()

    @property
    def passed(self) -> bool:
        return self._expired or monotonic() >= self._end

    def connect(self, host: str, port: int) -> socket.socket:
        """Connect to the first address that answers. A slow name lookup cannot be interrupted,
        but nothing connects after it when the time is over.
        """
        failed: OSError = OSError("the host has no address")
        for *_, address in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            left = self._end - monotonic()
            if left <= 0:
                raise TimeoutError
            try:
                connection = socket.create_connection((str(address[0]), port), left)
            except OSError as error:
                failed = error
                continue
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            self._watch(connection)
            return connection
        raise failed

    def _watch(self, connection: socket.socket) -> None:
        with self._lock:
            if self._expired:
                connection.close()
                raise TimeoutError
            # TLS takes over the original socket. A second handle still ends the connection.
            self._open.append(connection.dup())

    def _expire(self) -> None:
        with self._lock:
            self._expired = True
            for connection in self._open:
                with suppress(OSError):
                    connection.shutdown(socket.SHUT_RDWR)


class _Http(urllib.request.HTTPHandler):
    def __init__(self, deadline: _Deadline) -> None:
        super().__init__()
        self._deadline = deadline

    def http_open(self, req: urllib.request.Request) -> HTTPResponse:
        deadline = self._deadline

        class Connection(HTTPConnection):
            def connect(self) -> None:
                self.sock = deadline.connect(self.host, self.port)

        return self.do_open(Connection, req)


class _Https(urllib.request.HTTPSHandler):
    def __init__(self, deadline: _Deadline) -> None:
        super().__init__()
        self._deadline = deadline

    def https_open(self, req: urllib.request.Request) -> HTTPResponse:
        deadline = self._deadline

        class Connection(HTTPSConnection):
            def connect(self) -> None:
                plain = deadline.connect(self.host, self.port)
                try:
                    self.sock = ssl.create_default_context().wrap_socket(
                        plain, server_hostname=self.host
                    )
                except BaseException:
                    plain.close()
                    raise

        return self.do_open(Connection, req)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A credential, evidence, or a place must reach no address but the one in the code."""

    def redirect_request(self, *_values: object, **_named: object) -> None:
        return None


def open_once(request: urllib.request.Request, seconds: float, limit: int) -> HttpAnswer:
    """Return any answer, also a refusal. Without one, raise the error of the connection.

    The time covers the whole exchange: connecting, TLS, the headers, and the body. After it,
    every error is a TimeoutError.
    """
    with _Deadline(seconds) as deadline:
        try:
            answer = _exchange(request, deadline, seconds, limit)
        except Exception:
            if deadline.passed:
                raise TimeoutError from None
            raise
        if deadline.passed:
            # The end of the connection can look like the end of the answer.
            raise TimeoutError
        return answer


def _exchange(
    request: urllib.request.Request, deadline: _Deadline, seconds: float, limit: int
) -> HttpAnswer:
    opener = urllib.request.build_opener(
        # A proxy from the environment must not receive any of these requests.
        urllib.request.ProxyHandler({}),
        _Http(deadline),
        _Https(deadline),
        _NoRedirect,
    )
    try:
        with opener.open(request, timeout=seconds) as response:
            return HttpAnswer(response.status, _read(response, deadline, limit))
    except urllib.error.HTTPError as error:
        with error:
            body = _read(error, deadline, limit)
            return HttpAnswer(error.code, body, error.headers.get("Retry-After"))


def _read(response: Any, deadline: _Deadline, limit: int) -> bytes:
    found = bytearray()
    while len(found) <= limit:
        if deadline.passed:
            raise TimeoutError
        part = cast(bytes, response.read1(65536))
        if not part:
            return bytes(found)
        found.extend(part)
    raise ValueError("the answer is too large")


def json_object(raw: bytes) -> dict[str, Any]:
    """Read a JSON object. Anything else is an empty one."""
    try:
        value: object = json.loads(raw) if raw.strip() else {}
    except ValueError, RecursionError:
        return {}
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}
