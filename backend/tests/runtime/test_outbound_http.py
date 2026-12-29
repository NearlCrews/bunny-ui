"""One exchange with a host has one deadline, whatever the host does, and only one address."""

import socket
from collections.abc import Generator
from contextlib import contextmanager, suppress
from threading import Event, Thread
from time import monotonic
from urllib.request import Request

import pytest
from bunnyui.runtime.outbound_http import HttpAnswer, open_once

HEAD = b"HTTP/1.1 200 OK\r\n"
ANSWER = HEAD + b"Content-Length: 2\r\n\r\nok"
LIMIT = 1024


@contextmanager
def host(answer: bytes, pause: float = 0.0) -> Generator[tuple[int, list[bytes]]]:
    """Accept connections, keep what arrives, and answer at once or one byte at a time."""
    server, seen, ended = socket.create_server(("127.0.0.1", 0)), list[bytes](), Event()

    def serve() -> None:
        with suppress(OSError):
            while True:
                connection, _address = server.accept()
                with connection, suppress(OSError):
                    seen.append(connection.recv(65536))
                    if not pause:
                        connection.sendall(answer)
                        continue
                    for index in range(len(answer)):
                        connection.sendall(answer[index : index + 1])
                        if ended.wait(pause):
                            return

    thread = Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield server.getsockname()[1], seen
    finally:
        ended.set()
        server.shutdown(socket.SHUT_RDWR)
        server.close()
        thread.join(5)


@pytest.mark.parametrize(
    ("scheme", "answer"),
    [
        ("http", HEAD + b"X-Slow: " + b"a" * 100),
        ("http", HEAD + b"Content-Length: 100\r\n\r\n" + b"a" * 100),
        # Without a length, the end of the connection would look like the end of the answer.
        ("http", HEAD + b"\r\n" + b"a" * 100),
        ("http", b"HTTP/1.1 503 Busy\r\n\r\n" + b"a" * 100),
        # A record of a TLS handshake that never becomes complete.
        ("https", b"\x16\x03\x03\x40\x00\x02" + b"\x00" * 100),
    ],
    ids=["headers", "body", "body without a length", "refusal", "handshake"],
)
def test_a_host_that_sends_single_bytes_meets_the_deadline(scheme: str, answer: bytes) -> None:
    # The whole answer would take 30 seconds, and no single byte is late.
    with host(answer, pause=0.3) as (port, _seen):
        started = monotonic()
        with pytest.raises(TimeoutError):
            open_once(Request(f"{scheme}://127.0.0.1:{port}/"), 0.5, LIMIT)
        assert 0.4 < monotonic() - started < 15


def test_a_slow_name_lookup_connects_nowhere_after_the_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lookup = socket.getaddrinfo

    def slow(*values: object, **named: object) -> object:
        Event().wait(0.3)
        return lookup("127.0.0.1", *values[1:], **named)  # type: ignore[arg-type]

    with host(ANSWER) as (port, seen):
        monkeypatch.setattr(socket, "getaddrinfo", slow)
        with pytest.raises(TimeoutError):
            open_once(Request(f"http://fictional.invalid:{port}/"), 0.1, LIMIT)
        assert seen == []


def test_the_next_address_is_tried_when_one_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    lookup = socket.getaddrinfo

    def two(name: str, port: int, *values: object, **named: object) -> object:
        if name != "fictional.invalid":
            return lookup(name, port, *values, **named)  # type: ignore[arg-type]
        kind = (socket.AF_INET, socket.SOCK_STREAM, 6, "")
        return [(*kind, (address, port)) for address in ("127.0.0.2", "127.0.0.1")]

    with host(ANSWER) as (port, _seen):
        monkeypatch.setattr(socket, "getaddrinfo", two)
        found = open_once(Request(f"http://fictional.invalid:{port}/"), 5, LIMIT)
        assert found == HttpAnswer(200, b"ok")


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_a_proxy_of_the_environment_receives_nothing(
    monkeypatch: pytest.MonkeyPatch, scheme: str
) -> None:
    with host(ANSWER) as (port, _seen), host(ANSWER) as (proxy, received):
        for name in ("http_proxy", "https_proxy", "all_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy}")
        monkeypatch.delenv("no_proxy", raising=False)
        request = Request(f"{scheme}://127.0.0.1:{port}/")
        request.add_unredirected_header("Authorization", "Bearer fictional")
        with suppress(OSError):
            # The host has no certificate. Only the proxy matters here.
            open_once(request, 5, LIMIT)
        assert received == []


def test_a_redirect_is_an_answer_and_is_not_followed() -> None:
    with host(ANSWER) as (other, received):
        moved = f"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:{other}/\r\n"
        with host(moved.encode() + b"Content-Length: 0\r\n\r\n") as (port, _seen):
            assert open_once(Request(f"http://127.0.0.1:{port}/"), 5, LIMIT).status == 302
        assert received == []


def test_an_answer_above_the_limit_is_refused() -> None:
    body = b"a" * (LIMIT + 1)
    answer = HEAD + f"Content-Length: {len(body)}\r\n\r\n".encode() + body
    with host(answer) as (port, _seen), pytest.raises(ValueError, match="too large"):
        open_once(Request(f"http://127.0.0.1:{port}/"), 5, LIMIT)
