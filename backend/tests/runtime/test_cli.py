"""Runtime role dispatch and failure logs do not reveal sensitive inputs."""

import asyncio
import json
import logging
import os
import socket
import subprocess
import sys
from pathlib import Path
from threading import Event, Thread
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any, cast

import pytest
import uvicorn
from bunnyui.runtime import cli
from bunnyui.runtime.config import Config, ConfigError, validate_origin
from bunnyui.runtime.logging import SafeServerFormatter
from sqlalchemy.engine import URL
from starlette.types import Receive, Scope, Send
from uvicorn.config import STARTUP_FAILURE


def test_argument_errors_and_secret_file_failures_are_sanitized(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret = "fixture-do-not-log-this"
    assert cli.main(["recover", "--password", secret]) == 1
    assert cli.main([secret]) == 1
    monkeypatch.setenv("BUNNY_UI_DATABASE_PASSWORD_FILE", f"/missing/{secret}")
    assert cli.main(["worker"]) == 1
    captured = capsys.readouterr()
    assert secret not in captured.out + captured.err
    for line in captured.err.splitlines():
        assert json.loads(line)["event"] == "runtime_failed"


def test_database_health_is_light_and_hides_the_reason_of_a_failure() -> None:
    secret = "fixture-do-not-log-this"
    program = (
        "import sys; from bunnyui.runtime import database_health; code = database_health.main(); "
        "print(any(name.startswith(('bunnyui.api', 'bunnyui.services', 'uvicorn', 'fastapi')) "
        "for name in sys.modules)); sys.exit(code)"
    )
    result = subprocess.run(
        [sys.executable, "-c", program],
        env=os.environ
        | {
            "BUNNY_UI_DATABASE_PASSWORD_FILE": f"/missing/{secret}",
            "PYTHONPATH": os.pathsep.join(sys.path),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )
    assert result.returncode == 1
    assert result.stdout.strip() == "False"
    assert json.loads(result.stderr) == {"event": "runtime_failed", "role": "health"}


def test_server_formatter_discards_messages_and_exception_tracebacks() -> None:
    secret = "fixture-private-request-body-and-database-password"
    record = logging.LogRecord(
        "uvicorn.error",
        logging.ERROR,
        __file__,
        1,
        secret,
        (),
        (ValueError, ValueError(secret), None),
    )
    output = SafeServerFormatter().format(record)
    assert secret not in output
    assert json.loads(output) == {"event": "http_error", "level": "error"}


def test_main_dispatches_validated_config_and_recovery_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    password = tmp_path / "database-password"
    password.write_text("fixture-db")
    password.chmod(0o600)
    monkeypatch.setenv("BUNNY_UI_DATABASE_PASSWORD_FILE", str(password))
    captured: list[tuple[str, Config, str | None]] = []

    def role(
        role_name: str, config: Config, *, password_file: str | None = None, name: str | None = None
    ) -> int:
        assert name is None
        captured.append((role_name, config, password_file))
        return 0

    monkeypatch.setattr(cli, "run_role", role)
    assert cli.main(["recover", "--password-file", "/private/replacement"]) == 0
    assert captured[0][0] == "recover" and captured[0][2] == "/private/replacement"
    assert cli.main(["worker", "--password-file", "/private/replacement"]) == 1


class ReadyDatabase:
    def __init__(self, _url: object) -> None:
        pass

    def schema_ready(self) -> bool:
        return True

    def dispose(self) -> None:
        pass


def server_options(monkeypatch: pytest.MonkeyPatch, config: Config) -> dict[str, Any]:
    """Run the app role without a database, and return what it passes to Uvicorn."""

    def services(_config: object, _database: object) -> SimpleNamespace:
        return SimpleNamespace(
            auth=None,
            observations=None,
            plugins=None,
            sources=None,
            history=None,
            identities=None,
            commands=None,
            rules=None,
            messages=None,
            decoding=None,
            virtual_nodes=None,
            publications=None,
            analytics=None,
            questions=SimpleNamespace(expire=lambda: 0, work=lambda: False),
            analysis_settings=None,
            weather=None,
            workspace_pages=None,
            fleet=None,
            owner_management=None,
            movements=None,
            radio_setup=None,
            updates=None,
            web_name=None,
        )

    def application(*_services: object, **_options: object) -> object:
        return object()

    def no_sockets(_config: Config) -> list[socket.socket]:
        return []

    calls: list[dict[str, Any]] = []

    def serve(_application: object, _sockets: object, **options: Any) -> None:
        calls.append(options)

    with monkeypatch.context() as patched:
        patched.setattr(cli, "Database", ReadyDatabase)
        patched.setattr(cli, "compose", services)
        patched.setattr("bunnyui.api.app.create_app", application)
        patched.setattr(cli, "listen", no_sockets)
        patched.setattr(cli, "serve", serve)
        assert cli.run_role("app", config) == 0
    (options,) = calls
    return options


@pytest.mark.parametrize("proxies", [(), ("192.0.2.10", "198.51.100.0/24")])
def test_app_role_trusts_only_the_configured_proxies(
    monkeypatch: pytest.MonkeyPatch, proxies: tuple[str, ...]
) -> None:
    config = Config(URL.create("postgresql+psycopg"), "fixture", trusted_proxy_ips=proxies)
    options = server_options(monkeypatch, config)
    assert options["proxy_headers"] is bool(proxies)
    # An explicit empty list prevents Uvicorn from reading its own environment fallback.
    assert options["forwarded_allow_ips"] == list(proxies)


def test_a_failed_start_ends_with_a_failure(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    """Docker and the installer see a failed start only by the exit code."""
    secret = "fixture-do-not-log-this"

    async def broken(scope: Scope, _receive: Receive, send: Send) -> None:
        assert scope["type"] == "lifespan"
        await send({"type": "lifespan.startup.failed", "message": secret})

    def no_configuration(**_options: object) -> Config:
        return Config(URL.create("postgresql+psycopg"), "fixture")

    def run(*_arguments: object, **_options: object) -> int:
        cli.serve(cast(Any, broken), [socket.create_server(("127.0.0.1", 0))], log_config=None)
        return 0

    monkeypatch.setattr(cli.Config, "from_env", no_configuration)
    monkeypatch.setattr(cli, "run_role", run)
    assert cli.main(["app"]) == STARTUP_FAILURE != 0
    assert secret not in "".join(capfd.readouterr())


def test_open_event_stream_cannot_hold_up_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    # Docker sends SIGKILL 10 seconds after SIGTERM by default.
    assert 0 < cli.SHUTDOWN_GRACE_SECONDS < 10
    monkeypatch.setattr(cli, "SHUTDOWN_GRACE_SECONDS", 1)
    options = server_options(monkeypatch, Config(URL.create("postgresql+psycopg"), "fixture"))
    canceled = Event()

    async def endless(scope: Scope, _receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            raise RuntimeError("only HTTP is supported")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b": open\n\n", "more_body": True})
        try:
            await asyncio.Event().wait()
        finally:
            canceled.set()

    # Leave the process-wide logging setup alone. Every other option is the app role's own.
    server_configuration: dict[str, Any] = {**options, "port": 0, "log_config": None}
    server = uvicorn.Server(uvicorn.Config(endless, **server_configuration))
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = monotonic() + 10
        while not server.started and thread.is_alive() and monotonic() < deadline:
            sleep(0.01)
        assert server.started
        address = server.servers[0].sockets[0].getsockname()
        with socket.create_connection(address, timeout=5) as connection:
            connection.sendall(b"GET / HTTP/1.1\r\nHost: fixture.invalid\r\n\r\n")
            received = b""
            while b": open" not in received:
                chunk = connection.recv(4096)
                assert chunk, "the server closed the stream before shutdown"
                received += chunk
            server.should_exit = True
            # The client keeps its connection open throughout.
            thread.join(timeout=8)
            assert not thread.is_alive() and canceled.is_set()
    finally:
        server.should_exit = server.force_exit = True
        thread.join(timeout=5)


def test_recovery_reports_that_sessions_and_credentials_were_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    password = "fictional-replacement-password"
    replacement = tmp_path / "replacement"
    replacement.write_text(password)
    replacement.chmod(0o600)
    recovered: list[str] = []

    def services(_config: object, _database: object) -> SimpleNamespace:
        return SimpleNamespace(auth=SimpleNamespace(recover=recovered.append))

    monkeypatch.setattr(cli, "Database", ReadyDatabase)
    monkeypatch.setattr(cli, "compose", services)
    config = Config(URL.create("postgresql+psycopg"), "fixture")
    assert cli.run_role("recover", config, password_file=str(replacement)) == 0
    output = capsys.readouterr().out
    assert recovered == [password] and password not in output
    assert "All browser sessions and all API credentials were revoked." in output
    # The operator guide quotes the exact result.
    guide = Path(__file__).resolve().parents[2] / "AUTH.md"
    assert output.strip() in guide.read_text()


def test_compose_accepts_an_https_origin_and_keeps_the_loopback_fixture_default() -> None:
    document = (Path(__file__).resolve().parents[3] / "deploy/compose.yaml").read_text()
    shared, services = document.split("\nservices:\n", 1)
    fixture_origin = "http://127.0.0.1:${BUNNY_UI_APP_PORT:-4180}"
    assert f'BUNNY_UI_PUBLIC_ORIGIN: "${{BUNNY_UI_PUBLIC_ORIGIN:-{fixture_origin}}}"' in shared
    assert 'BUNNY_UI_ALLOW_INSECURE_HTTP: "${BUNNY_UI_ALLOW_INSECURE_HTTP:-true}"' in shared
    assert 'BUNNY_UI_TRUSTED_PROXY_IPS: "${BUNNY_UI_TRUSTED_PROXY_IPS:-}"' in services
    # No service replaces the shared origin with a fixed one.
    assert "BUNNY_UI_PUBLIC_ORIGIN" not in services
    assert validate_origin("http://127.0.0.1:4180", True) == ("http://127.0.0.1:4180", True)
    origin = "https://mesh.example.invalid"
    # Forgetting to turn the override off cannot weaken an HTTPS origin.
    assert validate_origin(origin, False) == validate_origin(origin, True) == (origin, False)
    with pytest.raises(ConfigError):
        validate_origin("http://mesh.example.invalid", True)
