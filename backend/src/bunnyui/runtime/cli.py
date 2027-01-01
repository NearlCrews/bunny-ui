"""Explicit process-role entry point without credentials in command arguments."""

import argparse
import getpass
import json
import signal
import socket
import sys
from collections.abc import Generator, Sequence
from contextlib import contextmanager, suppress
from threading import Event
from types import FrameType
from typing import TYPE_CHECKING, Any, Never

import uvicorn
from bunnyui.runtime.analysis_worker import AnalysisWorker
from bunnyui.runtime.composition import compose
from bunnyui.runtime.config import Config, read_secret_file
from bunnyui.runtime.database_health import worker_progress_path
from bunnyui.runtime.logging import server_log_config
from bunnyui.runtime.roles import mark_restored, run_connectors, run_worker
from bunnyui.runtime.summary_worker import SummaryWorker
from bunnyui.runtime.web_listeners import listen, web_path
from bunnyui.storage.database import Database
from bunnyui.storage.migrations import migrate

if TYPE_CHECKING:
    from fastapi import FastAPI

# An event stream never ends by itself. Uvicorn cancels whatever is still open after this
# delay, which leaves time for cleanup within Docker's default 10-second stop period.
SHUTDOWN_GRACE_SECONDS = 5
RECOVERY_RESULT = (
    "Owner password replaced. All browser sessions and all API credentials were revoked. "
    "Sign in with the new password, then create new API credentials."
)


class CLIArgumentError(ValueError):
    """Invalid CLI syntax without reflecting unknown argument values."""


class SafeArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        raise CLIArgumentError("invalid process role arguments")


@contextmanager
def shutdown_signals(stop: Event) -> Generator[None]:
    previous = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}

    def request_stop(_number: int, _frame: FrameType | None) -> None:
        stop.set()

    try:
        for number in previous:
            signal.signal(number, request_stop)
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def serve(app: FastAPI, sockets: list[socket.socket], **options: Any) -> None:
    """Answer on every socket until a signal ends the server."""
    try:
        with suppress(KeyboardInterrupt):
            uvicorn.Server(uvicorn.Config(app, **options)).run(sockets=sockets)
    finally:
        for opened in sockets:
            opened.close()


def _arguments(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = SafeArgumentParser(description="BunnyUI process roles")
    parser.add_argument(
        "role",
        choices=("migrate", "app", "worker", "connectors", "restored", "recover", "web-name"),
    )
    parser.add_argument(
        "--password-file", help="private replacement-password file for local recovery"
    )
    parser.add_argument("--name", help="name of the web page in Tailscale")
    arguments = parser.parse_args(argv)
    if arguments.password_file and arguments.role != "recover":
        raise CLIArgumentError("password file is only valid for local recovery")
    if arguments.name and arguments.role != "web-name":
        raise CLIArgumentError("name is only valid for the web name")
    return arguments


def run_role(
    role: str, config: Config, *, password_file: str | None = None, name: str | None = None
) -> int:
    database = Database(config.database_url)
    try:
        if role == "migrate":
            migrate(database, passwords=config.account_passwords)
            return 0
        if not database.schema_ready():
            raise RuntimeError("database schema is not ready")
        services = compose(config, database)
        if role == "app":
            from bunnyui.api.app import create_app

            app = create_app(
                services.auth,
                services.observations,
                services.plugins,
                public_origin=config.public_origin,
                allow_insecure_http=config.allow_insecure_http,
                ready=database.schema_ready,
                static_dir=config.static_dir,
                web_socket=web_path(config.web_dir) if config.web_dir is not None else None,
                source_service=services.sources,
                history_service=services.history,
                identity_service=services.identities,
                command_service=services.commands,
                rule_service=services.rules,
                virtual_node_service=services.virtual_nodes,
                message_service=services.messages,
                decoding_service=services.decoding,
                publication_service=services.publications,
                analytics_service=services.analytics,
                question_service=services.questions,
                analysis_settings_service=services.analysis_settings,
                weather_service=services.weather,
                movement_service=services.movements,
                radio_setup_service=services.radio_setup,
                update_service=services.updates,
                web_name_service=services.web_name,
                workspace_page_service=services.workspace_pages,
                fleet_service=services.fleet,
                owner_management_service=services.owner_management,
            )
            # The runs continue beside the API, so no request of a person waits for a model.
            analysis, ended = AnalysisWorker(services.questions), Event()
            workers = (analysis, SummaryWorker(database)) if config.fixture_mode else (analysis,)
            for worker in workers:
                worker.start(ended)
            try:
                serve(
                    app,
                    listen(config),
                    # An explicit list also overrides Uvicorn's FORWARDED_ALLOW_IPS fallback.
                    proxy_headers=bool(config.trusted_proxy_ips),
                    forwarded_allow_ips=list(config.trusted_proxy_ips),
                    access_log=False,
                    log_config=server_log_config(),
                    timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
                )
            finally:
                ended.set()
                for worker in workers:
                    worker.join()
            return 0
        if role == "restored":
            mark_restored(services)
            return 0
        if role == "recover":
            if password_file:
                password = read_secret_file(password_file)
            else:
                password = getpass.getpass("New owner password: ")
                if password != getpass.getpass("Confirm owner password: "):
                    raise CLIArgumentError("replacement passwords do not match")
            services.auth.recover(password)
            print(RECOVERY_RESULT)
            return 0
        if role == "web-name":
            from bunnyui.runtime.web_name_command import join_tailnet

            return join_tailnet(services.web_name, name)
        stop = Event()
        with shutdown_signals(stop):
            if role == "worker":
                run_worker(
                    database,
                    stop,
                    free_space_path=config.database_volume_path,
                    progress_path=worker_progress_path(),
                )
            elif role == "connectors":
                run_connectors(services, stop)
            else:
                raise CLIArgumentError("unknown process role")
        return 0
    finally:
        database.dispose()


def main(argv: Sequence[str] | None = None) -> int:
    role = "unknown"
    try:
        arguments = _arguments(argv)
        role = str(arguments.role)
        config = Config.from_env(role=role)
        return run_role(role, config, password_file=arguments.password_file, name=arguments.name)
    except KeyboardInterrupt:
        return 130
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1
    except Exception:
        # Exception strings and tracebacks can contain SQL credentials or input.
        print(json.dumps({"event": "runtime_failed", "role": role}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
