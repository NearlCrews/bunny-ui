"""Loopback HTTP readiness probe checks for Compose app health."""

from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from bunnyui.runtime.http_health import ProbeResult, host_header, main, probe_readiness


@contextmanager
def stub_server(
    status: int,
    body: bytes,
    *,
    received_hosts: list[str] | None = None,
    received_paths: list[str] | None = None,
) -> Generator[int]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if received_hosts is not None:
                received_hosts.append(self.headers.get("Host", ""))
            if received_paths is not None:
                received_paths.append(self.path)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield int(server.server_address[1])
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_probe_succeeds_only_on_200_ready_and_forwards_origin_host() -> None:
    hosts: list[str] = []
    paths: list[str] = []
    with stub_server(
        200,
        b'{"status":"ready"}',
        received_hosts=hosts,
        received_paths=paths,
    ) as port:
        result = probe_readiness(
            host="127.0.0.1",
            port=port,
            request_host="127.0.0.1:54321",
            timeout=2.0,
        )
        assert result == ProbeResult("ready", status=200)
        assert result.ok is True
        exit_code = main(
            {
                "BUNNY_UI_LISTEN_HOST": "0.0.0.0",
                "BUNNY_UI_LISTEN_PORT": str(port),
                "BUNNY_UI_PUBLIC_ORIGIN": "https://bunny.example.ts.net",
            },
            timeout=2.0,
        )
        assert exit_code == 0
    assert paths == ["/readyz", "/readyz"]
    assert hosts == ["127.0.0.1:54321", "bunny.example.ts.net"]


def test_probe_distinguishes_503_unexpected_status_and_invalid_body(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with stub_server(503, b'{"status":"unavailable"}') as port:
        result = probe_readiness(host="127.0.0.1", port=port, timeout=2.0)
        assert result == ProbeResult("not_ready", status=503)
        assert result.ok is False
        assert main({"BUNNY_UI_LISTEN_PORT": str(port)}, timeout=2.0) == 1
        record = json.loads(capsys.readouterr().err.strip())
        assert record == {"event": "app_health_failed", "outcome": "not_ready", "status": 503}

    with stub_server(400, b'{"code":"host_denied"}') as port:
        result = probe_readiness(host="127.0.0.1", port=port, timeout=2.0)
        assert result == ProbeResult("unexpected_status", status=400)
        assert result.ok is False

    with stub_server(200, b'{"status":"unavailable"}') as port:
        result = probe_readiness(host="127.0.0.1", port=port, timeout=2.0)
        assert result == ProbeResult("invalid_response", status=200)
        assert result.ok is False

    with stub_server(200, b"not-json") as port:
        result = probe_readiness(host="127.0.0.1", port=port, timeout=2.0)
        assert result == ProbeResult("invalid_response", status=200)
        assert result.ok is False


def test_probe_distinguishes_connection_refused(capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        unused_port = int(sock.getsockname()[1])
    result = probe_readiness(host="127.0.0.1", port=unused_port, timeout=1.0)
    assert result == ProbeResult("connection_refused", status=None)
    assert result.ok is False
    assert main({"BUNNY_UI_LISTEN_PORT": str(unused_port)}, timeout=1.0) == 1
    record = json.loads(capsys.readouterr().err.strip())
    assert record == {
        "event": "app_health_failed",
        "outcome": "connection_refused",
        "status": None,
    }


def test_probe_distinguishes_timeout_with_bounded_wait() -> None:
    stop = threading.Event()
    accepted: list[socket.socket] = []
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen(2)
    port = int(listener.getsockname()[1])

    def stall() -> None:
        listener.settimeout(0.2)
        while not stop.is_set():
            try:
                client, _ = listener.accept()
                accepted.append(client)
            except TimeoutError:
                continue
            except OSError:
                break

    thread = threading.Thread(target=stall, daemon=True)
    thread.start()
    try:
        started = time.monotonic()
        result = probe_readiness(host="127.0.0.1", port=port, timeout=0.3)
        elapsed = time.monotonic() - started
        assert result == ProbeResult("timeout", status=None)
        assert result.ok is False
        assert elapsed < 1.5
    finally:
        stop.set()
        listener.close()
        for client in accepted:
            client.close()
        thread.join(timeout=5)


def test_host_header_and_invalid_configuration_are_sanitized(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert host_header(None, listen_port=4180) == "127.0.0.1:4180"
    assert host_header("http://127.0.0.1:45123", listen_port=4180) == "127.0.0.1:45123"
    assert host_header("http://127.0.0.1:80", listen_port=4180) == "127.0.0.1"
    assert host_header("https://mesh.example.ts.net:443", listen_port=4180) == "mesh.example.ts.net"
    assert host_header("https://[::1]:8443", listen_port=4180) == "[::1]:8443"

    secret = "fixture-secret-origin-token"
    assert main({"BUNNY_UI_LISTEN_PORT": secret}) == 1
    assert main({"BUNNY_UI_PUBLIC_ORIGIN": f"https://user:{secret}@example.invalid"}) == 1
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    for line in captured.err.splitlines():
        assert json.loads(line) == {"event": "app_health_failed", "outcome": "invalid_config"}
