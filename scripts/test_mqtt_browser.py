"""Exercise synthetic MQTT observations through an owned compiled application."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import secrets
import signal
import stat
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from threading import Event
from typing import Any, cast

ROOT = Path(__file__).resolve().parents[1]
for package in (
    ROOT,
    ROOT / "backend/src",
    ROOT / "plugins/meshtastic_mqtt",
    ROOT / "plugins/meshtastic",
    ROOT / "plugins/meshtastic_direct",
    ROOT / "plugins/radio_io",
    ROOT / "plugins/meshcore",
):
    sys.path.insert(0, str(package))

import aiomqtt  # noqa: E402
from bunnyui.runtime.config import Config, read_secret_file  # noqa: E402
from bunnyui.runtime.source_supervisor import SourceSupervisor  # noqa: E402
from bunnyui.storage.source_tables import SourceConfigurationRow  # noqa: E402
from bunnyui_meshtastic_mqtt.generated.meshtastic import (  # noqa: E402
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
)
from sqlalchemy import select  # noqa: E402

from deploy.fixture import (  # noqa: E402
    HarnessError,
    Stack,
    initialize,
    load,
    local_environment,
    private_json,
    require_local_engine,
)
from deploy.mqtt_fixture import (  # noqa: E402
    BrokerFixture,
    owned_broker,
)
from deploy.mqtt_fixture import load as load_broker  # noqa: E402
from deploy.processes import exit_on_signals  # noqa: E402
from deploy.secret_files import ACCOUNT_PASSWORDS  # noqa: E402
from scripts.test_foundation_browser import fixture_database, redact  # noqa: E402


def private_metadata(path: Path) -> dict[str, Any]:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or not 0 < info.st_size <= 65536
        ):
            raise HarnessError("Fixture metadata must be a private owned regular file")
        value = json.loads(stream.read(65537))
    if not isinstance(value, dict):
        raise HarnessError("Fixture metadata is invalid")
    return cast(dict[str, Any], value)


def fixture(state: Path) -> tuple[Stack, BrokerFixture, dict[str, Any]]:
    stack = load(state)
    metadata = private_metadata(stack.directory / "browser.json")
    if (
        not stack.test
        or stack.fixture_mode
        or metadata.get("fixture_only") is not True
        or metadata.get("live_mqtt_fixture") is not True
        or metadata.get("project") != stack.project
        or metadata.get("origin") != stack.origin
    ):
        raise HarnessError("An owned empty synthetic MQTT browser profile is required")
    configured = Path(metadata["mqtt_config_file"])
    broker = load_broker(configured)
    if configured != broker.connection_file:
        raise HarnessError("Broker metadata must match its owned connection file")
    connection = private_metadata(configured)
    if (
        connection.get("fixture_only") is not True
        or connection.get("marker") != "bunny-ui-local-mqtt-v1"
        or connection.get("project") != broker.project
        or connection.get("host") != "127.0.0.1"
        or connection.get("prefix") != broker.prefix
        or not isinstance(connection.get("port"), int)
        or not 1 <= connection["port"] <= 65535
    ):
        raise HarnessError("An owned loopback synthetic MQTT broker is required")
    if broker.compose("port", "broker", "1883").strip() != f"127.0.0.1:{connection['port']}":
        raise HarnessError("Broker port must belong to its owned fixture project")
    for role in ("subscriber", "publisher"):
        if Path(connection[f"{role}_password_file"]) != broker.directory / f"{role}.password":
            raise HarnessError("Broker secret paths must remain in their owned fixture")
    return stack, broker, connection


def supervise(state: Path) -> None:
    stack, _, _ = fixture(state)
    database = fixture_database(stack.directory)
    stop = Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda _signum, _frame: stop.set())
    try:
        SourceSupervisor(
            Config(
                database_url=database.engine.url,
                setup_digest="",
                public_origin=stack.origin,
                fixture_mode=False,
                master_private_key_file=stack.directory / "secrets/master_private_key",
                observation_fingerprint_key_file=stack.directory
                / "secrets/observation_fingerprint_key",
                runtime_dir=stack.directory / "runtime",
            ),
            database,
        ).run(stop, poll_seconds=0.1)
    finally:
        database.dispose()


def envelope(port: portnums_pb2.PortNum, payload: bytes) -> bytes:
    packet = mesh_pb2.MeshPacket(
        id=secrets.randbelow(2**32 - 1) + 1,
        to=0xFFFFFFFF,
        hop_start=3,
        hop_limit=3,
        rx_time=int(time.time()),
    )
    setattr(packet, "from", 0x12345678)
    packet.decoded.portnum = port
    packet.decoded.payload = payload
    return mqtt_pb2.ServiceEnvelope(
        packet=packet, channel_id="Synthetic", gateway_id="!aabbccdd"
    ).SerializeToString()


async def publish(state: Path) -> None:
    stack, broker, connection = fixture(state)
    database = fixture_database(stack.directory)
    try:
        with database.session() as session:
            sources = list(session.scalars(select(SourceConfigurationRow)))
            eligible = [
                source
                for source in sources
                if source.settings.get("enabled") is True
                and source.settings.get("hostname") == "127.0.0.1"
                and source.settings.get("port") == connection["port"]
                and source.settings.get("tls") is False
                and source.settings.get("topics") == [f"{broker.prefix}/2/e/#"]
            ]
            if len(eligible) != 1:
                raise HarnessError("Exactly one matching synthetic source must be enabled")
    finally:
        database.dispose()
    logger = logging.Logger("bunnyui.fixture.mqtt-browser")
    logger.disabled, logger.propagate = True, False
    user = mesh_pb2.User(id="!12345678", long_name="Synthetic Browser MQTT Node", short_name="SYN")
    position = mesh_pb2.Position(
        latitude_i=451000000,
        longitude_i=111000000,
        precision_bits=15,
        time=int(time.time()),
    )
    async with aiomqtt.Client(
        "127.0.0.1",
        connection["port"],
        username="publisher",
        password=read_secret_file(broker.directory / "publisher.password"),
        identifier="synthetic-browser-publisher",
        protocol=aiomqtt.ProtocolVersion.V311,
        clean_session=True,
        will=None,
        timeout=3,
        logger=logger,
    ) as client:
        topic = f"{broker.prefix}/2/e/Synthetic/!aabbccdd"
        for port, payload in (
            (portnums_pb2.NODEINFO_APP, user.SerializeToString()),
            (portnums_pb2.POSITION_APP, position.SerializeToString()),
        ):
            await client.publish(topic, envelope(port, payload), qos=1, retain=False)


def stop_process(process: subprocess.Popen[bytes] | subprocess.Popen[str]) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGTERM)
    try:
        process.wait(timeout=20)
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=5)


def browser_run(environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
    arguments = [
        str(ROOT / "node_modules/.bin/playwright"),
        "test",
        "--config",
        "playwright.mqtt.config.ts",
    ]
    with subprocess.Popen(
        arguments,
        cwd=ROOT,
        env=environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=180)
        finally:
            if process.poll() is None:
                stop_process(process)
        if process.returncode is None:
            raise HarnessError("The owned browser process did not complete")
        return subprocess.CompletedProcess(arguments, process.returncode, stdout, stderr)


def run() -> int:
    require_local_engine()
    stack = initialize(test=True, app_port=None, fixture_mode=False)
    password = secrets.token_urlsafe(32)
    password_file = stack.directory / "secrets/browser_password"
    password_file.write_text(password + "\n")
    os.chmod(password_file, 0o600)
    supervisor: subprocess.Popen[bytes] | None = None
    output = stack.directory / "mqtt-browser-results"
    output.mkdir(mode=0o700)
    private_values = (
        password,
        read_secret_file(stack.directory / "secrets/setup_token"),
        *(
            read_secret_file(stack.directory / "secrets" / name)
            for name in ("database_password", *ACCOUNT_PASSWORDS)
        ),
        read_secret_file(stack.directory / "secrets/master_private_key"),
        read_secret_file(stack.directory / "secrets/observation_fingerprint_key"),
    )
    print(f"Owned synthetic MQTT browser fixture: {stack.directory}", flush=True)
    try:
        with owned_broker() as broker:
            connection = private_metadata(broker.connection_file)
            private_values += (
                read_secret_file(broker.directory / "subscriber.password"),
                read_secret_file(broker.directory / "publisher.password"),
            )
            private_json(
                stack.directory / "browser.json",
                {
                    "fixture_only": True,
                    "live_mqtt_fixture": True,
                    "project": stack.project,
                    "origin": stack.origin,
                    "username": "synthetic-mqtt-browser",
                    "password_file": str(password_file),
                    "setup_token_file": str(stack.directory / "secrets/setup_token"),
                    "mqtt_config_file": str(broker.connection_file),
                },
            )
            if connection["host"] != "127.0.0.1":
                raise HarnessError("The synthetic broker must remain on loopback")
            stack.database_up()
            stack.up()
            stack.compose("stop", "--timeout", "15", "connectors")
            with (stack.directory / "supervisor.log").open("wb") as log:
                supervisor = subprocess.Popen(
                    [sys.executable, __file__, "supervisor", "--state", str(stack.directory)],
                    cwd=ROOT,
                    env=local_environment(),
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    result = browser_run(
                        {
                            **local_environment(),
                            "BUNNY_UI_BROWSER_STATE": str(stack.directory),
                            "BUNNY_UI_BROWSER_PYTHON": sys.executable,
                        },
                    )
                    sanitized = redact(result.stdout + result.stderr, private_values)
                    (stack.directory / "mqtt-browser.log").write_text(sanitized)
                    print(sanitized, end="", flush=True)
                    if supervisor.poll() is not None:
                        raise HarnessError("The owned synthetic supervisor exited unexpectedly")
                    return result.returncode
                finally:
                    stop_process(supervisor)
                    supervisor = None
    finally:
        try:
            if supervisor is not None:
                stop_process(supervisor)
            for diagnostic in [stack.directory / "supervisor.log", *output.rglob("*")]:
                if diagnostic.is_file() and diagnostic.suffix in {".md", ".txt", ".json", ".log"}:
                    diagnostic.write_text(redact(diagnostic.read_text(), private_values))
        finally:
            stack.down(volumes=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", nargs="?", choices=("run", "publish", "supervisor"), default="run"
    )
    parser.add_argument("--state", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    environment = local_environment()
    os.environ.clear()
    os.environ.update(environment)
    try:
        if args.command == "run":
            if args.state is not None:
                raise HarnessError("A new owned fixture is required for browser acceptance")
            exit_on_signals()
            return run()
        if args.state is None:
            raise HarnessError("The synthetic operation requires an owned fixture state")
        if args.command == "publish":
            asyncio.run(publish(args.state))
        else:
            supervise(args.state)
        return 0
    except Exception:
        print(
            "Synthetic MQTT browser check failed; inspect private fixture diagnostics",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
