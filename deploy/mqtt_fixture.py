"""Operate a uniquely owned, authenticated local Mosquitto integration fixture.

Mosquitto2.1.4 image verified2026-12-23 against official-images and RegistryV2.
https://raw.githubusercontent.com/docker-library/official-images/master/library/eclipse-mosquitto
Official source revision32079a6019fcd80e3fb9ba99efaf03a12787a0f5.
https://mosquitto.org/documentation/plugins/password-file/
https://mosquitto.org/documentation/plugins/acl-file/
https://github.com/pyca/cryptography/blob/51.0.1/docs/x509/tutorial.rst
Only this helper's private cache states and local Docker engine are accepted.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import secrets
import socket
import ssl
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from deploy.fixture import HarnessError, local_environment, private_json, require_local_engine

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".cache/bunny-ui/mqtt-fixtures"
IMAGE = (
    "docker.io/library/eclipse-mosquitto@sha256:"
    "339bc867f81aff6a22c106563858b2b52612b38e4aa783d8a8e018202168d984"
)
MARKER = "bunny-ui-local-mqtt-v1"
PROJECT = re.compile(r"bunny-ui-mqtt-[a-f0-9]{12}")
OWNER_LABEL = "org.bunnyui.owner"
FIXTURE_LABEL = "org.bunnyui.fixture"


def _private(path: Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def _certificate_files(directory: Path, project: str) -> None:
    now = datetime.now(UTC)
    root_key = ec.generate_private_key(ec.SECP256R1())
    root_name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BunnyUI Fixture CA")])
    ca = (
        x509.CertificateBuilder()
        .subject_name(root_name)
        .issuer_name(root_name)
        .public_key(root_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=2))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, True, True, False, False), True
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(root_key.public_key()), False)
        .sign(root_key, hashes.SHA256())
    )
    server_key = ec.generate_private_key(ec.SECP256R1())
    leaf = (
        x509.CertificateBuilder()
        .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")]))
        .issuer_name(ca.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), True)
        .add_extension(
            x509.KeyUsage(True, False, False, False, False, False, False, False, False), True
        )
        .add_extension(
            x509.SubjectAlternativeName(
                [
                    x509.DNSName("localhost"),
                    x509.DNSName(project + "-broker"),
                    x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")),
                ]
            ),
            False,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(server_key.public_key()), False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(root_key.public_key()), False
        )
        .sign(root_key, hashes.SHA256())
    )
    _private(directory / "ca.pem", ca.public_bytes(serialization.Encoding.PEM))
    _private(directory / "server.pem", leaf.public_bytes(serialization.Encoding.PEM))
    _private(
        directory / "server.key",
        server_key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ),
    )


@dataclass(frozen=True)
class BrokerFixture:
    directory: Path
    project: str
    uid: int
    gid: int

    @property
    def connection_file(self) -> Path:
        return self.directory / "connection.json"

    @property
    def prefix(self) -> str:
        return "synthetic/" + self.project

    @property
    def environment(self) -> dict[str, str]:
        return {
            **local_environment(),
            "BUNNY_UI_MQTT_PROJECT": self.project,
            "BUNNY_UI_MQTT_DIRECTORY": str(self.directory),
            "BUNNY_UI_MQTT_UID": str(self.uid),
            "BUNNY_UI_MQTT_GID": str(self.gid),
        }

    def _run(self, arguments: list[str], *, timeout: int = 90) -> str:
        require_local_engine()
        try:
            result = subprocess.run(
                arguments,
                cwd=ROOT,
                env=self.environment,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            raise HarnessError("Owned MQTT fixture command could not complete") from error
        if result.returncode:
            path = self.directory / f"failure-{uuid4().hex[:8]}.log"
            _private(path, (result.stdout + result.stderr).encode())
            raise HarnessError(
                "Owned MQTT fixture operation failed; inspect its private diagnostics"
            )
        return result.stdout

    def compose(self, *arguments: str, timeout: int = 90) -> str:
        return self._run(
            [
                "docker",
                "compose",
                "--env-file",
                "/dev/null",
                "--project-name",
                self.project,
                "--file",
                str(ROOT / "deploy/mqtt.fixture.yaml"),
                *arguments,
            ],
            timeout=timeout,
        )

    def up(self) -> None:
        require_local_engine()
        if not (self.directory / "hash-ready").exists():
            self._run(
                [
                    "docker",
                    "run",
                    "--rm",
                    "--network",
                    "none",
                    "--read-only",
                    "--name",
                    self.project + "-passwords",
                    "--user",
                    f"{self.uid}:{self.gid}",
                    "--cap-drop",
                    "ALL",
                    "--label",
                    f"{OWNER_LABEL}={self.project}",
                    "--label",
                    f"{FIXTURE_LABEL}=mqtt-v1",
                    "--mount",
                    f"type=bind,src={self.directory},dst=/fixture",
                    "--tmpfs",
                    "/tmp:rw,mode=1777",
                    "--tmpfs",
                    "/mosquitto/data",
                    "--tmpfs",
                    "/mosquitto/log",
                    "--entrypoint",
                    "/usr/bin/mosquitto_passwd",
                    IMAGE,
                    "-U",
                    "/fixture/passwords",
                ]
            )
            os.chmod(self.directory / "passwords", 0o600)
            _private(self.directory / "hash-ready", b"hashed\n")
        self.compose("up", "--detach", timeout=120)
        self._connection_metadata()

    def _connection_metadata(self) -> None:
        ports: dict[str, int] = {}
        for name, internal in (("port", "1883"), ("tls_port", "8883")):
            value = self.compose("port", "broker", internal).strip()
            if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", value):
                raise HarnessError("MQTT fixture ports must be exclusively IPv4 loopback")
            ports[name] = int(value.rsplit(":", 1)[1])
        self.wait_ready(ports["tls_port"])
        private_json(
            self.connection_file,
            {
                "fixture_only": True,
                "marker": MARKER,
                "project": self.project,
                "host": "127.0.0.1",
                **ports,
                "prefix": self.prefix,
                "subscriber": "subscriber",
                "publisher": "publisher",
                "subscriber_password_file": str(self.directory / "subscriber.password"),
                "publisher_password_file": str(self.directory / "publisher.password"),
                "ca_file": str(self.directory / "ca.pem"),
                "image": IMAGE,
            },
        )

    def logs(self) -> str:
        value = self.compose("logs", "--no-color", "broker")
        path = self.directory / "broker.log"
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w") as stream:
            stream.write(value)
        return value

    def wait_ready(self, port: int) -> None:
        context = ssl.create_default_context(cafile=str(self.directory / "ca.pem"))
        deadline = time.monotonic() + 15
        while True:
            try:
                with (
                    socket.create_connection(("127.0.0.1", port), timeout=1) as stream,
                    context.wrap_socket(stream, server_hostname="127.0.0.1"),
                ):
                    return
            except OSError, ssl.SSLError:
                if time.monotonic() >= deadline:
                    raise HarnessError("Owned MQTT fixture did not become TLS ready") from None
                time.sleep(0.1)

    def restart(self) -> None:
        self.compose("restart", "broker")
        # Docker may reassign ephemeral host ports when a container restarts.
        self._connection_metadata()

    def down(self) -> None:
        # The project prefix, private marker, and resource labels prevent selecting
        # existing application stacks or arbitrary Docker resources.
        load(self.directory)
        require_local_engine()
        for kind in ("container", "network", "volume"):
            ids = self._run(
                [
                    "docker",
                    kind,
                    "ls",
                    "-q",
                    *(["--all"] if kind == "container" else []),
                    "--filter",
                    f"label={OWNER_LABEL}={self.project}",
                ]
            ).split()
            for resource in ids:
                labels = json.loads(
                    self._run(
                        [
                            "docker",
                            kind,
                            "inspect",
                            resource,
                            "--format",
                            "{{json .Config.Labels}}"
                            if kind == "container"
                            else "{{json .Labels}}",
                        ]
                    )
                )
                if (
                    labels.get(OWNER_LABEL) != self.project
                    or labels.get(FIXTURE_LABEL) != "mqtt-v1"
                ):
                    raise HarnessError(
                        "Refusing to clean resources without fixture ownership labels"
                    )
        self.compose("down", "--remove-orphans", "--volumes", "--timeout", "10")
        helpers = self._run(
            [
                "docker",
                "container",
                "ls",
                "--all",
                "-q",
                "--filter",
                f"label={OWNER_LABEL}={self.project}",
            ]
        ).split()
        for helper in helpers:
            self._run(["docker", "container", "rm", "--force", helper])


def initialize() -> BrokerFixture:
    require_local_engine()
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    project = "bunny-ui-mqtt-" + uuid4().hex[:12]
    directory = CACHE / project
    directory.mkdir(mode=0o700)
    fixture = BrokerFixture(directory, project, os.getuid(), os.getgid())
    subscriber, publisher = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    _private(directory / "subscriber.password", subscriber.encode())
    _private(directory / "publisher.password", publisher.encode())
    _private(directory / "passwords", f"subscriber:{subscriber}\npublisher:{publisher}\n".encode())
    _private(
        directory / "acl",
        (
            f"user subscriber\ntopic read {fixture.prefix}/#\n"
            f"user publisher\ntopic write {fixture.prefix}/#\n"
            f"topic write synthetic-outside/{fixture.project}/#\n"
        ).encode(),
    )
    _certificate_files(directory, project)
    config = (
        "allow_anonymous false\n"
        "global_plugin /usr/lib/mosquitto_password_file.so\n"
        "plugin_opt_password_file /fixture/passwords\n"
        "global_plugin /usr/lib/mosquitto_acl_file.so\nplugin_opt_acl_file /fixture/acl\n"
        "persistence true\npersistence_location /mosquitto/data/\nautosave_interval 1\n"
        "log_dest stdout\nlog_type all\nconnection_messages true\n"
        "listener 1883\nlistener 8883\ncertfile /fixture/server.pem\nkeyfile /fixture/server.key\n"
        "tls_version tlsv1.2\n"
    )
    _private(directory / "mosquitto.conf", config.encode())
    private_json(
        directory / "state.json",
        {
            "marker": MARKER,
            "fixture_only": True,
            "project": project,
            "uid": fixture.uid,
            "gid": fixture.gid,
            "image": IMAGE,
        },
    )
    return fixture


def load(path: Path) -> BrokerFixture:
    directory = path.resolve()
    if directory.is_file():
        directory = directory.parent
    if (
        directory.parent != CACHE.resolve()
        or not PROJECT.fullmatch(directory.name)
        or directory.stat().st_uid != os.getuid()
        or directory.stat().st_mode & 0o077
    ):
        raise HarnessError("MQTT fixture state must be a private owned local fixture directory")
    state_file = directory / "state.json"
    if (
        state_file.is_symlink()
        or not state_file.is_file()
        or state_file.stat().st_uid != os.getuid()
        or state_file.stat().st_mode & 0o077
    ):
        raise HarnessError("MQTT fixture marker must be a private regular file")
    data = json.loads(state_file.read_text())
    if (
        data.get("marker") != MARKER
        or data.get("fixture_only") is not True
        or data.get("project") != directory.name
        or data.get("image") != IMAGE
        or data.get("uid") != os.getuid()
        or data.get("gid") != os.getgid()
    ):
        raise HarnessError("MQTT fixture ownership marker does not match")
    return BrokerFixture(directory, directory.name, data["uid"], data["gid"])


@contextmanager
def owned_broker() -> Generator[BrokerFixture]:
    fixture = initialize()
    try:
        fixture.up()
        yield fixture
    finally:
        try:
            fixture.logs()
        finally:
            fixture.down()
