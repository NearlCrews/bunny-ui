"""The app answers on its port and on a private socket, and never confuses the two."""

import asyncio
import http.client
import json
import socket
import stat
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from typing import Any, cast

import pytest
import uvicorn
from bunnyui.api.errors import install_handlers
from bunnyui.api.middleware import RequestBoundary
from bunnyui.runtime.config import Config
from bunnyui.runtime.web_listeners import listen, web_path
from fastapi import FastAPI, Request
from sqlalchemy.engine import URL
from starlette.types import Message, Scope

LOCAL = "http://127.0.0.1:4180"
NAME = "bunnyui.fictional.ts.net"
PHONE = "100.64.0.9"


def configuration(web_dir: Path | None) -> Config:
    return Config(URL.create("postgresql+psycopg"), "fixture", listen_port=0, web_dir=web_dir)


@contextmanager
def served(web_dir: Path, **options: object) -> Generator[int]:
    """Run the real server behind the real boundary, and say on which port."""
    app = FastAPI()
    app.add_middleware(RequestBoundary, origin=LOCAL, web_socket=web_path(web_dir))
    install_handlers(app)

    @app.get("/seen")
    def seen(request: Request) -> dict[str, object]:
        client = request.client
        return {
            "origin": request.state.origin,
            "address": client.host if client else None,
            "scheme": request.url.scheme,
        }

    sockets = listen(configuration(web_dir))
    # As the app role does, trust nobody unless a test names a proxy.
    settings: dict[str, Any] = {"proxy_headers": False, "log_config": None, **options}
    server = uvicorn.Server(uvicorn.Config(app, **settings))
    thread = Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    try:
        deadline = monotonic() + 10
        while not server.started and thread.is_alive() and monotonic() < deadline:
            sleep(0.01)
        assert server.started
        yield sockets[0].getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        for opened in sockets:
            opened.close()


def ask(target: int | Path, *headers: tuple[str, str]) -> tuple[int, dict[str, object]]:
    if isinstance(target, int):
        connection = http.client.HTTPConnection("127.0.0.1", target, timeout=5)
    else:
        connection = http.client.HTTPConnection("private", timeout=5)
        connection.sock = socket.socket(socket.AF_UNIX)
        connection.sock.connect(str(web_path(target)))
    try:
        connection.putrequest("GET", "/seen", skip_host=True)
        for name, value in headers:
            connection.putheader(name, value)
        connection.endheaders()
        answer = connection.getresponse()
        body = answer.read()
        # Uvicorn itself refuses a request without a host, in plain text.
        return answer.status, json.loads(body) if body.startswith(b"{") else {}
    finally:
        connection.close()


def test_each_way_has_its_own_origin_and_client_address(tmp_path: Path) -> None:
    with served(tmp_path) as port:
        status, body = ask(port, ("Host", "127.0.0.1:4180"), ("X-Forwarded-For", PHONE))
        assert (status, body) == (200, {"origin": LOCAL, "address": "127.0.0.1", "scheme": "http"})
        for address in (PHONE, "fd7a:115c:a1e0::9"):
            status, body = ask(tmp_path, ("Host", NAME), ("X-Forwarded-For", address))
            assert (status, body) == (
                200,
                {"origin": f"https://{NAME}", "address": address, "scheme": "https"},
            )


def test_neither_way_accepts_the_host_of_the_other(tmp_path: Path) -> None:
    with served(tmp_path) as port:
        status, body = ask(port, ("Host", NAME), ("X-Forwarded-For", PHONE))
        assert (status, body["code"]) == (400, "host_denied")
        status, body = ask(tmp_path, ("Host", "127.0.0.1:4180"), ("X-Forwarded-For", PHONE))
        assert (status, body["code"]) == (400, "host_denied")


@pytest.mark.parametrize(
    "headers",
    [
        (("Host", NAME),),
        (("Host", NAME), ("X-Forwarded-For", "127.0.0.1")),
        (("Host", NAME), ("X-Forwarded-For", "192.0.2.1")),
        (("Host", NAME), ("X-Forwarded-For", f"{PHONE}, {PHONE}")),
        (("Host", NAME), ("X-Forwarded-For", PHONE), ("X-Forwarded-For", PHONE)),
        (("Host", NAME), ("X-Forwarded-For", "someone")),
        (("Host", f"{NAME}:443"), ("X-Forwarded-For", PHONE)),
        (("Host", f"{NAME}."), ("X-Forwarded-For", PHONE)),
        (("Host", "ts.net"), ("X-Forwarded-For", PHONE)),
        (("Host", "bunnyui.ts.net"), ("X-Forwarded-For", PHONE)),
        (("Host", "bunnyui.fictional.ts.net.example"), ("X-Forwarded-For", PHONE)),
        (("Host", "bunnyui"), ("X-Forwarded-For", PHONE)),
        (("X-Forwarded-For", PHONE),),
    ],
)
def test_the_private_way_refuses_what_the_publisher_never_sends(
    tmp_path: Path, headers: tuple[tuple[str, str], ...]
) -> None:
    with served(tmp_path):
        status, _body = ask(tmp_path, *headers)
    assert status == 400


def test_a_configured_proxy_has_no_say_on_the_private_way(tmp_path: Path) -> None:
    with served(tmp_path, proxy_headers=True, forwarded_allow_ips=["127.0.0.1"]) as port:
        _status, body = ask(port, ("Host", "127.0.0.1:4180"), ("X-Forwarded-For", "192.0.2.7"))
        assert body["address"] == "192.0.2.7"
        # The proxy has its own allowed host, and cannot borrow the name on the tailnet.
        assert ask(port, ("Host", NAME), ("X-Forwarded-For", PHONE))[0] == 400
        headers = (("Host", NAME), ("X-Forwarded-For", PHONE), ("X-Forwarded-Proto", "http"))
        assert ask(tmp_path, *headers)[1]["scheme"] == "https"


def test_only_the_private_socket_gets_its_rules(tmp_path: Path) -> None:
    """Another Unix socket gets neither its rules nor those of the port."""
    path = str(web_path(tmp_path))
    answers: list[int] = []

    async def app(_scope: object, _receive: object, _send: object) -> None:
        raise AssertionError("the request passed")

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Message) -> None:
        if message["type"] == "http.response.start":
            answers.append(cast(int, message["status"]))

    boundary = RequestBoundary(app, origin=LOCAL, web_socket=web_path(tmp_path))
    private = [(b"host", NAME.encode()), (b"x-forwarded-for", PHONE.encode())]
    local = [(b"host", b"127.0.0.1:4180")]
    for server, headers in (
        (None, private),
        (None, local),
        ((path, 4180), private),
        ((path, None), local),
        (("127.0.0.1", None), local),
        ((f"{path}x", None), private),
        ((f"{path}x", None), local),
    ):
        scope: Scope = {
            "type": "http",
            "method": "GET",
            "path": "/seen",
            "query_string": b"",
            "headers": headers,
            "server": server,
            "client": None,
        }
        asyncio.run(boundary(scope, receive, send))
    assert answers == [400] * 7


def test_the_private_socket_replaces_an_old_one_and_is_private(tmp_path: Path) -> None:
    web_path(tmp_path).touch()
    port, private = listen(configuration(tmp_path))
    try:
        assert stat.S_IMODE(web_path(tmp_path).stat().st_mode) == 0o600
        assert port.family == socket.AF_INET and private.family == socket.AF_UNIX
    finally:
        port.close()
        private.close()


@pytest.mark.parametrize("missing", ["absent", "x" * 120])
def test_the_port_opens_although_the_private_socket_cannot(
    tmp_path: Path, missing: str, capsys: pytest.CaptureFixture[str]
) -> None:
    (port,) = listen(configuration(tmp_path / missing))
    port.close()
    line = capsys.readouterr().err
    assert json.loads(line)["event"] == "web_socket_failed" and str(tmp_path) not in line


def test_without_a_directory_there_is_only_the_port(capsys: pytest.CaptureFixture[str]) -> None:
    (port,) = listen(configuration(None))
    port.close()
    assert capsys.readouterr().err == ""
