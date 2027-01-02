"""Operate only uniquely owned, local BunnyUI fixture Compose projects."""

from __future__ import annotations

import argparse
import base64
import dataclasses
import fcntl
import grp
import hashlib
import http.cookiejar
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import IO, Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from deploy.processes import exit_on_signals
from deploy.secret_files import initialize_secrets, provision_account_passwords

DEPLOY = Path(__file__).resolve().parent
ROOT = DEPLOY.parent
CACHE = ROOT / ".cache/bunny-ui/deploy"
MARKER = "bunny-ui-local-fixture-v1"
PROJECT_PATTERN = re.compile(r"^bunny-ui-m1-[a-f0-9]{12}$")
IMAGE_PREFIX = "bunny-ui-fixture:"
PUBLISHER_IMAGE_PREFIX = "bunny-ui-publisher:"
IMAGE_OWNER_LABEL = "org.bunnyui.owner"
IMAGE_FIXTURE_LABEL = "org.bunnyui.fixture"
IMAGE_FIXTURE_VALUE = "app-v1"
SHUTDOWN_SECONDS = "35"
MAINTENANCE_SECONDS = 1800
# These tables hold message text only until it is processed, the addresses of connected apps, a
# link that signs in to Tailscale, or the check of a radio that has no source yet.
# A backup keeps their shape, not their rows.
TRANSIENT_TABLES = (
    "rule_message_input",
    "message_input",
    "radio_command_text",
    "virtual_node_status",
    "publication_status",
    "web_name_status",
    "radio_check",
)


def local_environment() -> dict[str, str]:
    """Pass only local Docker client settings, never unrelated host credentials."""
    allowed = {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TMPDIR",
        "XDG_RUNTIME_DIR",
        "DOCKER_HOST",
        "DOCKER_CONTEXT",
        "DOCKER_CONFIG",
        "DOCKER_API_VERSION",
        "DOCKER_TLS_VERIFY",
        "DOCKER_CERT_PATH",
        "DOCKER_BUILDKIT",
        "BUILDKIT_PROGRESS",
    }
    return {key: value for key, value in os.environ.items() if key in allowed}


class HarnessError(Exception):
    """Safe operator error, containing no secret values or connection URLs."""


def private_json(path: Path, value: object) -> None:
    with path.open("w", encoding="utf-8") as stream:
        os.chmod(path, 0o600)
        json.dump(value, stream, indent=2)
        stream.write("\n")


def sync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def durable_private_json(path: Path, value: object) -> None:
    directory = path.parent
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise HarnessError("Fixture state requires a private directory owned by the current user")
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.stem}-", dir=directory)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            os.fchmod(stream.fileno(), 0o600)
            json.dump(value, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, path)
        sync_directory(directory)
    finally:
        temporary_path.unlink(missing_ok=True)


def archive_digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def free_port() -> int:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        return int(listener.getsockname()[1])


def require_local_engine() -> None:
    context = os.environ.get("DOCKER_CONTEXT")
    endpoint = os.environ.get("DOCKER_HOST") if not context else None
    if endpoint is None:
        arguments = ["docker", "context", "inspect"]
        if context:
            arguments.append(context)
        result = subprocess.run(
            [*arguments, "--format", "{{.Endpoints.docker.Host}}"],
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )
        if result.returncode:
            raise HarnessError("Cannot inspect the selected Docker context")
        endpoint = result.stdout.strip()
    if not endpoint.startswith("unix://"):
        raise HarnessError("Fixture commands require a local Docker Unix-socket endpoint")


def serial_group(fallback: int) -> int:
    """Return the group that this host lets use its serial ports. Its name differs by system."""
    for name in ("dialout", "uucp"):
        try:
            return grp.getgrnam(name).gr_gid
        except KeyError:
            continue
    return fallback


@dataclasses.dataclass(frozen=True)
class Stack:
    directory: Path
    project: str
    app_port: int
    test: bool
    uid: int
    gid: int
    fixture_mode: bool = True

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.app_port}"

    @property
    def environment(self) -> dict[str, str]:
        return {
            **local_environment(),
            "BUNNY_UI_PROJECT": self.project,
            "BUNNY_UI_UID": str(self.uid),
            "BUNNY_UI_GID": str(self.gid),
            "BUNNY_UI_SECRET_DIR": str(self.directory / "secrets"),
            "BUNNY_UI_APP_PORT": str(self.app_port),
            "BUNNY_UI_TEST_DATABASE_PORT": "0",
            "BUNNY_UI_RUNTIME_DIR": str(self.directory / "runtime"),
            "BUNNY_UI_PUBLISHER_DIR": str(self.publisher),
            "BUNNY_UI_FINDER_DIR": str(self.finder),
            "BUNNY_UI_SERIAL_GID": str(serial_group(self.gid)),
            "BUNNY_UI_FIXTURE_MODE": "true" if self.fixture_mode else "false",
        }

    @property
    def publisher(self) -> Path:
        """The directory exists only in a fixture that includes the optional publisher."""
        return self.directory / "publisher"

    @property
    def finder(self) -> Path:
        """The directory exists only in a fixture that looks for radios."""
        return self.directory / "finder"

    def command(self, *arguments: str) -> list[str]:
        result = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "--project-name",
            self.project,
            "--file",
            str(DEPLOY / "compose.yaml"),
        ]
        if self.test:
            result.extend(["--file", str(DEPLOY / "compose.test.yaml")])
        if self.publisher.is_dir():
            result.extend(["--file", str(DEPLOY / "compose.publisher.yaml")])
        if self.finder.is_dir():
            # The finder has another user and the same group, also in an earlier fixture.
            self.finder.chmod(0o770)
            result.extend(["--file", str(DEPLOY / "compose.radios.yaml")])
        return [*result, *arguments]

    def compose(self, *arguments: str, timeout: int = 120) -> str:
        try:
            result = subprocess.run(
                self.command(*arguments),
                cwd=ROOT,
                env=self.environment,
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise HarnessError("Fixture operation exceeded its time limit") from error
        if result.returncode:
            diagnostic = self.directory / f"failure-{uuid.uuid4().hex[:8]}.log"
            diagnostic.write_text(result.stdout + result.stderr)
            os.chmod(diagnostic, 0o600)
            raise HarnessError(f"Fixture operation failed; private diagnostic: {diagnostic}")
        return result.stdout

    def database_up(self) -> None:
        with self.operation_lock():
            self._start_database()
            if self.test:
                port_text = self.compose("port", "database", "5432").strip()
                if not re.fullmatch(r"127\.0\.0\.1:[0-9]+", port_text):
                    raise HarnessError("Test database did not publish exclusively on IPv4 loopback")
                private_json(
                    self.directory / "connection.json",
                    {
                        "fixture_only": True,
                        "project": self.project,
                        "host": "127.0.0.1",
                        "port": int(port_text.rsplit(":", 1)[1]),
                        "name": "bunnyui",
                        "user": "bunnyui",
                        "password_file": str(self.directory / "secrets/database_password"),
                    },
                )

    def _start_database(self) -> None:
        self.compose("up", "--detach", "--wait", "--wait-timeout", "90", "database")

    def up(self, *, build: bool = True) -> None:
        with self.operation_lock():
            self._up(build=build)

    @contextmanager
    def operation_lock(self) -> Generator[None]:
        descriptor = os.open(self.directory / "operation.lock", os.O_CREAT | os.O_RDWR, 0o600)
        try:
            os.fchmod(descriptor, 0o600)
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise HarnessError("Another operation is running for this fixture") from error
            yield
        finally:
            os.close(descriptor)

    def _up(self, *, build: bool) -> None:
        self.reject_pending_restore()
        provision_account_passwords(self.directory / "secrets")
        if build:
            self._build()
        self.reject_pending_restore()
        self.compose(
            "up",
            "--detach",
            "--no-build",
            "--wait",
            "--wait-timeout",
            str(MAINTENANCE_SECONDS),
            timeout=MAINTENANCE_SECONDS + 180,
        )

    def build(self) -> None:
        """Build without a start, which a pending restore also allows."""
        with self.operation_lock():
            self._build()

    def _build(self) -> None:
        images = ["app", "publisher"] if self.publisher.is_dir() else ["app"]
        self.compose("build", *images, timeout=MAINTENANCE_SECONDS)

    def missing_image(self) -> bool:
        for tag in self.image_tags:
            listed = self.docker("image", "ls", "--quiet", tag)
            if listed.returncode:
                raise HarnessError("Cannot inspect owned fixture image tags")
            if not listed.stdout.strip():
                return True
        return False

    @property
    def restore_pending(self) -> Path:
        return self.directory / "restore-pending.json"

    def reject_pending_restore(self) -> None:
        if self.restore_pending.exists() or self.restore_pending.is_symlink():
            raise HarnessError("Restore is pending; retry restore with a verified fixture backup")

    @property
    def image_tags(self) -> tuple[str, ...]:
        if not PROJECT_PATTERN.fullmatch(self.project):
            raise HarnessError("Refusing to address an image outside an owned fixture project")
        prefixes = [IMAGE_PREFIX]
        if self.publisher.is_dir():
            prefixes.append(PUBLISHER_IMAGE_PREFIX)
        return tuple(prefix + self.project for prefix in prefixes)

    def docker(self, *arguments: str, timeout: int = 30) -> subprocess.CompletedProcess[str]:
        require_local_engine()
        try:
            return subprocess.run(
                ["docker", *arguments],
                cwd=ROOT,
                env=local_environment(),
                text=True,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise HarnessError("Fixture Docker operation exceeded its time limit") from error

    def _remove_owned_image(self, tag: str) -> None:
        require_local_engine()
        loaded = load(self.directory)
        if loaded.project != self.project:
            raise HarnessError("Refusing to remove an image outside this owned fixture project")
        for filter_expr in (
            f"label=com.docker.compose.project={self.project}",
            f"ancestor={tag}",
        ):
            active = self.docker("container", "ls", "--all", "--quiet", "--filter", filter_expr)
            if active.returncode:
                raise HarnessError("Cannot verify active containers before image cleanup")
            if active.stdout.strip():
                return
        listed = self.docker("image", "ls", "--quiet", tag)
        if listed.returncode:
            raise HarnessError("Cannot inspect owned fixture image tags")
        if not listed.stdout.strip():
            return
        inspected = self.docker("image", "inspect", tag)
        if inspected.returncode:
            if "no such image" in inspected.stderr.lower():
                return
            raise HarnessError("Cannot verify owned fixture image labels")
        try:
            raw_records: object = json.loads(inspected.stdout)
        except ValueError as error:
            raise HarnessError("Cannot parse owned fixture image metadata") from error
        if not isinstance(raw_records, list):
            raise HarnessError("Cannot verify owned fixture image metadata")
        records = cast(list[object], raw_records)
        if len(records) != 1 or not isinstance(records[0], dict):
            raise HarnessError("Cannot verify owned fixture image metadata")
        metadata = cast(dict[str, object], records[0])
        raw_repo_tags = metadata.get("RepoTags")
        raw_config = metadata.get("Config")
        raw_labels = (
            cast(dict[str, object], raw_config).get("Labels")
            if isinstance(raw_config, dict)
            else None
        )
        if (
            not isinstance(raw_repo_tags, list)
            or tag not in cast(list[object], raw_repo_tags)
            or not isinstance(raw_labels, dict)
            or cast(dict[str, object], raw_labels).get(IMAGE_OWNER_LABEL) != self.project
            or cast(dict[str, object], raw_labels).get(IMAGE_FIXTURE_LABEL) != IMAGE_FIXTURE_VALUE
        ):
            raise HarnessError(
                "Refusing to remove an image without matching fixture ownership labels"
            )
        removed = self.docker("image", "rm", tag)
        if removed.returncode and "no such image" not in removed.stderr.lower():
            raise HarnessError("Cannot remove owned fixture image tag")

    def down(self, *, volumes: bool = False) -> None:
        with self.operation_lock():
            arguments = ["down", "--remove-orphans", "--timeout", SHUTDOWN_SECONDS]
            if volumes:
                arguments.append("--volumes")
            self.compose(*arguments)
            if volumes:
                for tag in self.image_tags:
                    self._remove_owned_image(tag)

    def backup(self) -> Path:
        with self.operation_lock():
            return self._backup()

    def _backup(self) -> Path:
        self.reject_pending_restore()
        destination = self.directory / "backups"
        destination.mkdir(mode=0o700, exist_ok=True)
        sync_directory(self.directory)
        path = destination / f"backup-{uuid.uuid4().hex}.dump"
        manifest = path.with_suffix(".json")
        try:
            with path.open("xb") as stream:
                os.chmod(path, 0o600)
                result = subprocess.run(
                    self.command(
                        "exec",
                        "--no-TTY",
                        "database",
                        "pg_dump",
                        "--username=bunnyui",
                        "--dbname=bunnyui",
                        "--format=custom",
                        "--schema=public",
                        "--no-owner",
                        "--no-acl",
                        *(f"--exclude-table-data=public.{table}" for table in TRANSIENT_TABLES),
                    ),
                    cwd=ROOT,
                    env=self.environment,
                    stdout=stream,
                    stderr=subprocess.PIPE,
                    timeout=MAINTENANCE_SECONDS,
                    check=False,
                )
                if result.returncode or path.stat().st_size < 5:
                    self._backup_failed(result.stderr)
                os.fsync(stream.fileno())
            durable_private_json(
                manifest,
                {
                    "marker": MARKER,
                    "project": self.project,
                    "sha256": archive_digest(path),
                },
            )
            return path
        except BaseException as error:
            manifest.unlink(missing_ok=True)
            path.unlink(missing_ok=True)
            if isinstance(error, subprocess.TimeoutExpired):
                self._backup_failed(error.stderr, timed_out=True)
            raise

    def _backup_failed(self, stderr: bytes | None, *, timed_out: bool = False) -> None:
        diagnostic = self.directory / f"backup-failure-{uuid.uuid4().hex[:8]}.log"
        with diagnostic.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(stderr or b"The dump did not contain an archive.\n")
        reason = "timed out" if timed_out else "failed"
        raise HarnessError(f"Fixture database backup {reason}; private diagnostic: {diagnostic}")

    def restore(self, backup: Path) -> None:
        with self.operation_lock():
            self._restore(backup)

    def _restore(self, backup: Path) -> None:
        backup = backup.resolve(strict=True)
        if backup.parent != (self.directory / "backups").resolve():
            raise HarnessError("Restore accepts only this fixture project's own backups")
        manifest = json.loads(backup.with_suffix(".json").read_text())
        if (
            manifest.get("marker") != MARKER
            or manifest.get("project") != self.project
            or manifest.get("sha256") != archive_digest(backup)
        ):
            raise HarnessError("Fixture backup identity or checksum does not match")
        # The migration needs the image, and `up` cannot build it while the marker exists.
        if self.missing_image():
            self._build()
        self._start_database()
        durable_private_json(
            self.restore_pending,
            {
                "marker": MARKER,
                "project": self.project,
                "backup": backup.name,
                "sha256": manifest["sha256"],
            },
        )
        provision_account_passwords(self.directory / "secrets")
        self.compose("stop", "--timeout", SHUTDOWN_SECONDS, "app", "worker", "connectors")
        self._restore_archive(backup)
        self.compose("run", "--rm", "--no-deps", "migrate", "migrate", timeout=MAINTENANCE_SECONDS)
        self.compose("run", "--rm", "--no-deps", "migrate", "restored", timeout=MAINTENANCE_SECONDS)
        self.restore_pending.unlink()
        sync_directory(self.directory)
        self._up(build=False)

    def recover(self) -> None:
        """Replace the owner password in a one-off app container, while the app is stopped.

        The app is the only service whose database account can change the owner. The container
        publishes no port. It asks on this terminal, or reads two lines from another input.
        """
        with self.operation_lock():
            self.reject_pending_restore()
            self._start_database()
            self.compose("stop", "--timeout", SHUTDOWN_SECONDS, "app")
            terminal = () if sys.stdin.isatty() else ("--no-TTY",)
            recovered = subprocess.run(
                self.command("run", "--rm", "--no-deps", *terminal, "app", "recover"),
                cwd=ROOT,
                env=self.environment,
                check=False,
            )
            if recovered.returncode:
                raise HarnessError(
                    "Owner recovery is unconfirmed, and the app remains stopped. "
                    "Run recover again to set and confirm the password"
                )
            try:
                self.compose(
                    "up",
                    "--detach",
                    "--no-build",
                    "--no-deps",
                    "--wait",
                    "--wait-timeout",
                    "90",
                    "app",
                )
            except HarnessError as error:
                raise HarnessError(
                    f"Owner password changed. The app failed to restart. {error}"
                ) from error

    def _unpack(self, archive: IO[bytes], sql: IO[bytes]) -> subprocess.CompletedProcess[bytes]:
        """Write an archive's application schema as SQL without changing the database."""
        return subprocess.run(
            self.command(
                "exec",
                "--no-TTY",
                "database",
                "pg_restore",
                "--username=bunnyui",
                "--schema=public",
                "--no-owner",
                "--no-acl",
                "--file=-",
            ),
            cwd=ROOT,
            env=self.environment,
            stdin=archive,
            stdout=sql,
            stderr=subprocess.PIPE,
            timeout=MAINTENANCE_SECONDS,
            check=False,
        )

    def require_sealed(self, backup: Path, secret: str, table: str) -> None:
        """Refuse a backup that contains this secret in a readable form."""
        with tempfile.TemporaryFile(dir=self.directory) as sql, backup.open("rb") as archive:
            os.fchmod(sql.fileno(), 0o600)
            if self._unpack(archive, sql).returncode:
                raise HarnessError("The fixture backup cannot be read")
            sql.seek(0)
            contents = sql.read()
        if (
            re.search(rb"^COPY \S*\b%s\b.*\n(?!\\\.)" % table.encode(), contents, re.MULTILINE)
            is None
        ):
            raise HarnessError("The fixture backup lacks the table of the secret")
        value = secret.encode()
        readable = (value, base64.b64encode(value).rstrip(b"="), value.hex().encode())
        if any(form in contents for form in readable):
            raise HarnessError("The fixture backup contains a secret in a readable form")

    def _restore_archive(self, backup: Path) -> None:
        # pg_restore --clean cannot drop inherited partition constraints. Replace
        # this owned application's schema and its verified archive atomically.
        with tempfile.TemporaryFile(dir=self.directory) as sql, backup.open("rb") as stream:
            os.fchmod(sql.fileno(), 0o600)
            sql.write(b"BEGIN;\nDROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;\n")
            sql.flush()
            prepared = self._unpack(stream, sql)
            if prepared.returncode:
                self._restore_failed(prepared.stderr)
            acknowledgement = secrets.token_hex(32).encode("ascii")
            sql.seek(0, os.SEEK_END)
            sql.write(b"\nCOMMIT;\nSELECT '" + acknowledgement + b"';\n")
            sql.flush()
            sql.seek(0)
            restored = subprocess.run(
                self.command(
                    "exec",
                    "--no-TTY",
                    "database",
                    "psql",
                    "--username=bunnyui",
                    "--dbname=bunnyui",
                    "--no-psqlrc",
                    "--quiet",
                    "--tuples-only",
                    "--no-align",
                    "--set=ON_ERROR_STOP=1",
                    "--file=-",
                ),
                cwd=ROOT,
                env=self.environment,
                stdin=sql,
                capture_output=True,
                timeout=MAINTENANCE_SECONDS,
                check=False,
            )
            if restored.returncode:
                self._restore_failed(restored.stderr)
            if acknowledgement not in (restored.stdout or b"").splitlines():
                self._restore_failed(
                    b"Restore completion acknowledgement was not received.\n"
                    + (restored.stderr or b"")
                )

    def _restore_failed(self, stderr: bytes | None) -> None:
        diagnostic = self.directory / f"restore-failure-{uuid.uuid4().hex[:8]}.log"
        with diagnostic.open("xb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(stderr or b"")
        raise HarnessError("Fixture restore failed; application roles remain stopped")


def initialize(
    *,
    test: bool,
    app_port: int | None,
    fixture_mode: bool = True,
    publisher: bool = False,
    radios: bool = False,
) -> Stack:
    if os.getuid() == 0:
        raise HarnessError("Run the local fixture harness as a non-root host user")
    os.umask(0o077)
    CACHE.mkdir(parents=True, exist_ok=True, mode=0o700)
    project = "bunny-ui-m1-" + uuid.uuid4().hex[:12]
    directory = CACHE / project
    directory.mkdir(mode=0o700)
    initialize_secrets(directory / "secrets")
    (directory / "runtime").mkdir(mode=0o700)
    if publisher:
        for name in ("sockets", "state", "web"):
            (directory / "publisher" / name).mkdir(mode=0o700, parents=True)
    if radios:
        (directory / "finder").mkdir(mode=0o700)
    stack = Stack(
        directory,
        project,
        app_port or (free_port() if test else 4180),
        test,
        os.getuid(),
        os.getgid(),
        fixture_mode,
    )
    private_json(
        directory / "state.json",
        {
            "marker": MARKER,
            "project": stack.project,
            "app_port": stack.app_port,
            "test": stack.test,
            "uid": stack.uid,
            "gid": stack.gid,
            "fixture_mode": stack.fixture_mode,
        },
    )
    return stack


def load(path: Path) -> Stack:
    if os.getuid() == 0:
        raise HarnessError("Run the local fixture harness as a non-root host user")
    directory = path.resolve(strict=True)
    if directory.parent != CACHE.resolve():
        raise HarnessError("Fixture state must be inside this checkout's private cache")
    if directory.stat().st_uid != os.getuid() or directory.stat().st_mode & 0o077:
        raise HarnessError("Fixture directory must be private and owned by the current user")
    state_file = directory / "state.json"
    if (
        state_file.is_symlink()
        or not state_file.is_file()
        or state_file.stat().st_uid != os.getuid()
        or state_file.stat().st_mode & 0o077
    ):
        raise HarnessError("Fixture state must be private and owned by the current user")
    value = json.loads(state_file.read_text())
    project = value.get("project", "")
    if (
        value.get("marker") != MARKER
        or not PROJECT_PATTERN.fullmatch(project)
        or directory.name != project
        or value.get("uid") != os.getuid()
    ):
        raise HarnessError("This is not an owned BunnyUI fixture project")
    return Stack(
        directory,
        project,
        int(value["app_port"]),
        bool(value["test"]),
        int(value["uid"]),
        int(value["gid"]),
        bool(value.get("fixture_mode", True)),
    )


class Browser:
    def __init__(self, stack: Stack) -> None:
        self.stack = stack
        self.client = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def request(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> Any:
        try:
            with self._open(method, path, body, idempotency_key) as response:
                return json.load(response)
        except urllib.error.HTTPError as error:
            raise HarnessError(f"Fixture HTTP check failed with status {error.code}") from error

    def status(self, method: str, path: str, body: dict[str, Any] | None = None) -> int:
        try:
            with self._open(method, path, body, None) as response:
                return int(response.status)
        except urllib.error.HTTPError as error:
            return error.code

    def _open(
        self, method: str, path: str, body: dict[str, Any] | None, idempotency_key: str | None
    ) -> Any:
        headers = {"Origin": self.stack.origin, "Content-Type": "application/json"}
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        request = urllib.request.Request(
            self.stack.origin + path,
            data=None if body is None else json.dumps(body).encode(),
            method=method,
            headers=headers,
        )
        return self.client.open(request, timeout=10)


def check_publisher(stack: Stack) -> None:
    """The publisher holds its own state, and reaches nothing else of this deployment."""
    mounts: dict[str, set[str]] = {}
    networks: dict[str, set[str]] = {}
    containers: dict[str, str] = {}
    targets = ["database:5432", "app:4180"]
    ports = {"database": 5432, "app": 4180, "connectors": 4403}
    for service in ("database", "app", "worker", "connectors", "publisher"):
        container = stack.compose("ps", "--quiet", service).strip()
        inspected = stack.docker("container", "inspect", container)
        if inspected.returncode:
            raise HarnessError("Cannot inspect the containers of this fixture")
        record = json.loads(inspected.stdout)[0]
        containers[service] = container
        mounts[service] = {
            str(Path(item["Source"]).relative_to(stack.directory))
            for item in record["Mounts"]
            if Path(item["Source"]).is_relative_to(stack.directory)
        }
        networks[service] = {
            name.rsplit("_", 1)[1] for name in record["NetworkSettings"]["Networks"]
        }
        if service in ports:
            joined = record["NetworkSettings"]["Networks"].values()
            addresses = [item["IPAddress"] for item in joined]
            if not addresses or not all(addresses):
                raise HarnessError(f"The {service} service has no address")
            targets += [f"{address}:{ports[service]}" for address in addresses]
    if mounts["publisher"] != {"publisher/sockets", "publisher/state", "publisher/web"}:
        raise HarnessError("The publisher has more than its own directories")
    if networks["publisher"] != {"tailnet"}:
        raise HarnessError("The publisher shares a network with another service")
    for service, expected in (
        ("app", {"publisher/web"}),
        ("worker", set[str]()),
        ("connectors", {"publisher/sockets"}),
    ):
        if {item for item in mounts[service] if item.startswith("publisher")} != expected:
            raise HarnessError(f"The {service} service can read the publisher's state")
        if ("secrets/master_private_key" in mounts[service]) != (service == "connectors"):
            raise HarnessError("Only the connectors service may open a sealed secret")
    # The publisher image has no shell, so another program tries from inside its network.
    container = containers["publisher"]
    attempt = (
        "import socket, sys\n"
        "for target in sys.argv[1:]:\n"
        "    try:\n"
        "        socket.create_connection(target.split(':'), 3)\n"
        "    except OSError:\n"
        "        continue\n"
        "    raise SystemExit(42)\n"
    )
    tried = stack.docker(
        "run",
        "--rm",
        f"--network=container:{container}",
        "--entrypoint=python",
        stack.image_tags[0],
        "-c",
        attempt,
        *targets,
        timeout=90,
    )
    if tried.returncode:
        raise HarnessError("The publisher can reach another service through the network")
    # Its one way to the page is the socket, which it cannot replace.
    visit = (
        "import os, socket\n"
        "path = '/run/bunnyui-web/web.sock'\n"
        "page = socket.socket(socket.AF_UNIX)\n"
        "page.connect(path)\n"
        "page.sendall(b'GET /healthz HTTP/1.1\\r\\nHost: bunnyui.fictional.ts.net\\r\\n'\n"
        "    b'X-Forwarded-For: 100.64.0.9\\r\\nConnection: close\\r\\n\\r\\n')\n"
        "assert b' 200 ' in page.recv(64)\n"
        "try:\n"
        "    os.unlink(path)\n"
        "except OSError:\n"
        "    raise SystemExit(0)\n"
        "raise SystemExit(42)\n"
    )
    visited = stack.docker(
        "run",
        "--rm",
        "--network=none",
        f"--volumes-from={container}",
        f"--user={stack.uid}:{stack.gid}",
        "--entrypoint=python",
        stack.image_tags[0],
        "-c",
        visit,
    )
    if visited.returncode:
        raise HarnessError("The publisher has no way to the page, or too much of one")


# One device of each kind that a host can have, by its Linux number. No
# host has so many USB serial ports that the two at the end exist.
OTHER_DEVICES = {
    "memory": ("c", 1, 1),
    "screen": ("c", 4, 0),
    "built-in serial port": ("c", 4, 64),
    "tunnel": ("c", 10, 200),
    "file system": ("c", 10, 229),
    "keyboard": ("c", 13, 64),
    "camera": ("c", 81, 0),
    "bus": ("c", 89, 0),
    "sound": ("c", 116, 1),
    "raw USB": ("c", 189, 0),
    "graphics": ("c", 226, 0),
    "disk": ("b", 8, 0),
    "solid-state disk": ("b", 259, 0),
}
# Docker allows this one in every container, and a rule cannot take it away. Without the right to
# administer a network, which no service has, opening it creates nothing.
DOCKER_DEVICES = ["tunnel"]
USB_PORTS = {"ttyACM": ("c", 166, 250), "ttyUSB": ("c", 188, 250)}
# Docker also permits the console, but its file on the host belongs to root. It is not opened,
# because it is a device of this computer.
HOST_DEVICE_PROBE = """
import json, os
root = "/dev/bunny-ui-host/"
seen = {name: os.listdir(root + name) for name in ("pts", "shm")}
seen["console"] = any(os.access(root + "console", mode) for mode in (os.R_OK, os.W_OK))
print(json.dumps(seen))
"""
DEVICE_PROBE = """
import errno, json, os, stat, sys
allowed = []
for name, (kind, major, minor) in json.loads(sys.argv[1]).items():
    path = "/tmp/device"
    mode = stat.S_IFCHR if kind == "c" else stat.S_IFBLK
    os.mknod(path, 0o600 | mode, os.makedev(major, minor))
    try:
        os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
        allowed.append(name)
    except OSError as error:
        # A missing device is reported only after the rules allowed its kind.
        if error.errno != errno.EPERM:
            allowed.append(name)
    os.unlink(path)
print(json.dumps(allowed))
"""


def check_devices(stack: Stack) -> None:
    """Of the host's devices, the connectors reach USB serial ports, and the finder reaches none.

    No device of this computer is opened. A separate container gets the same rules and the right
    to make its own device files, and tries one of each kind there.
    """
    for service, expected in (
        ("connectors", [*DOCKER_DEVICES, *USB_PORTS]),
        ("finder", DOCKER_DEVICES),
    ):
        container = stack.compose("ps", "--quiet", service).strip()
        record = json.loads(stack.docker("container", "inspect", container).stdout)[0]
        host = record["HostConfig"]
        if host["Privileged"] or host["Devices"] or host["CapAdd"] or host["CapDrop"] != ["ALL"]:
            raise HarnessError(f"The {service} service has more rights than its rules")
        rules = [f"--device-cgroup-rule={rule}" for rule in host["DeviceCgroupRules"] or ()]
        tried = stack.docker(
            "run",
            "--rm",
            "--network=none",
            "--user=0",
            "--cap-drop=ALL",
            "--cap-add=MKNOD",
            "--tmpfs=/tmp:rw,dev",
            *rules,
            "--entrypoint=python",
            stack.image_tags[0],
            "-c",
            DEVICE_PROBE,
            json.dumps({**OTHER_DEVICES, **USB_PORTS}),
        )
        if tried.returncode or json.loads(tried.stdout) != expected:
            raise HarnessError(f"The {service} service reaches other devices than expected")
        seen = stack.compose(
            "exec",
            "--no-TTY",
            service,
            "python",
            "-c",
            HOST_DEVICE_PROBE,
        )
        if json.loads(seen) != {"pts": [], "shm": [], "console": False}:
            raise HarnessError(
                f"The {service} service sees the terminals, the memory, or the console of the host"
            )
    container = stack.compose("ps", "--quiet", "finder").strip()
    record = json.loads(stack.docker("container", "inspect", container).stdout)[0]
    own = {
        str(Path(item["Source"]).relative_to(stack.directory))
        for item in record["Mounts"]
        if Path(item["Source"]).is_relative_to(stack.directory)
    }
    if own != {"finder"} or any("PASSWORD" in item for item in record["Config"]["Env"]):
        raise HarnessError("The finder has more than its own directory")


def smoke(stack: Stack) -> None:
    if not stack.test:
        raise HarnessError("Smoke checks require an explicitly initialized test fixture")
    if (
        stack.compose(
            "exec",
            "--no-TTY",
            "worker",
            "python",
            "-c",
            "from pathlib import Path; import os; "
            "p = Path('/database-space'); print(p.is_dir() and not any(p.iterdir()) "
            "and os.statvfs(p).f_blocks > 0)",
        ).strip()
        != "True"
    ):
        raise HarnessError("The worker did not receive only the database free-space directory")
    resource_limits = json.loads(
        stack.compose(
            "exec",
            "--no-TTY",
            "connectors",
            "python",
            "-c",
            "import json; from pathlib import Path; "
            "p=Path('/sys/fs/cgroup'); "
            "print(json.dumps({n:(p/n).read_text().strip() for n in "
            "('memory.max','memory.swap.max','pids.max','cpu.max')}))",
        )
    )
    cpu = resource_limits["cpu.max"].split()
    if (
        resource_limits["memory.max"] != str(1024**3)
        or resource_limits["memory.swap.max"] != "0"
        or resource_limits["pids.max"] != "64"
        or len(cpu) != 2
        or cpu[0] == "max"
        or int(cpu[0]) != int(cpu[1])
    ):
        raise HarnessError("Connector resource limits do not match the validated budget")
    if stack.publisher.is_dir():
        check_publisher(stack)
    if stack.finder.is_dir():
        check_devices(stack)
    browser = Browser(stack)
    password = secrets.token_urlsafe(32)
    browser.request(
        "POST",
        "/api/v1/setup",
        {
            "setup_token": (stack.directory / "secrets/setup_token").read_text().strip(),
            "username": "fixture-owner",
            "password": password,
        },
    )
    credentials = {"username": "fixture-owner", "password": password}
    browser.request("POST", "/api/v1/auth/login", credentials)
    if stack.finder.is_dir():
        # This names ports and opens none. A search of the network or Bluetooth would leave
        # this computer, so the test does not start one.
        found = browser.request("POST", "/api/v1/radio-setup/searches", {"transport": "serial"})
        if found["state"] != "ready":
            raise HarnessError("The app does not reach the finder")
    deadline = time.monotonic() + 20
    before: dict[str, Any] = {}
    while time.monotonic() < deadline:
        before = browser.request("GET", "/api/v1/snapshot")
        if before["nodes"]:
            break
        time.sleep(0.2)
    if not before.get("nodes"):
        raise HarnessError("Fixture connector did not produce a projected node")
    node = before["nodes"][0]
    original = node["watched"]
    # The replay never uses this key, and the backup must not reveal it.
    provider_key = "sk-or-v1-" + secrets.token_hex(32)
    browser.request(
        "PUT",
        "/api/v1/analysis/provider/key",
        {"revision": 0, "key": provider_key},
        idempotency_key=str(uuid.uuid4()),
    )
    # A new installation is already paused, so only a resumed one shows that a restore pauses it.
    control = browser.request("GET", "/api/v1/commands/control")
    resumed = browser.request(
        "PUT",
        "/api/v1/commands/control",
        {**control, "paused": False},
        idempotency_key=str(uuid.uuid4()),
    )
    if resumed["paused"] is not False:
        raise HarnessError("Fixture transmissions did not resume before the backup")
    sql = (
        "exec",
        "--no-TTY",
        "database",
        "psql",
        "--username=bunnyui",
        "--dbname=bunnyui",
        "--no-psqlrc",
        "--quiet",
        "--tuples-only",
        "--no-align",
        "--set=ON_ERROR_STOP=1",
        "-c",
    )
    stack.compose(
        *sql,
        "CREATE SCHEMA sibling; CREATE TABLE sibling.retained (value int); "
        "INSERT INTO sibling.retained VALUES (1)",
    )
    backup = stack.backup()
    stack.require_sealed(backup, provider_key, "analysis_settings")
    browser.request(
        "PUT",
        f"/api/v1/nodes/{node['id']}/watched",
        {"watched": not original},
        idempotency_key=str(uuid.uuid4()),
    )
    deadline = time.monotonic() + 10
    changed = False
    while time.monotonic() < deadline:
        snapshot = browser.request("GET", "/api/v1/snapshot")
        if any(
            item["id"] == node["id"] and item["watched"] != original for item in snapshot["nodes"]
        ):
            changed = True
            break
        time.sleep(0.2)
    if not changed:
        raise HarnessError("Projector did not apply the durable watched-node mutation")
    stack.compose(*sql, "UPDATE sibling.retained SET value = 2")
    stack.down()
    stack.restore(backup)
    if stack.compose(*sql, "SELECT value FROM sibling.retained").strip() != "2":
        raise HarnessError("Restore changed a schema outside the backed-up application")
    browser = Browser(stack)
    browser.request("POST", "/api/v1/auth/login", credentials)
    restored = browser.request("GET", "/api/v1/snapshot")
    if restored.get("transmissions_paused") is not True:
        raise HarnessError("Restore did not pause transmissions")
    if restored["cursor"].split(":", 1)[0] == before["cursor"].split(":", 1)[0]:
        raise HarnessError("Restore did not change the event epoch")
    restored_node = next((item for item in restored["nodes"] if item["id"] == node["id"]), None)
    if restored_node is None or restored_node["watched"] != original:
        raise HarnessError("Restore did not recover the backed-up node projection")
    check_recovery(stack, browser, credentials)
    print(
        "Fixture setup, sign-in, projection, backup, epoch-changing restore, "
        "and owner recovery passed"
    )


def check_recovery(stack: Stack, browser: Browser, credentials: dict[str, str]) -> None:
    """Run the documented command, and require that only the new password works afterward."""
    password = secrets.token_urlsafe(32)
    recovered = subprocess.run(
        [sys.executable, str(Path(__file__)), "--state", str(stack.directory), "recover"],
        cwd=ROOT,
        env=local_environment(),
        input=f"{password}\n{password}\n",
        text=True,
        capture_output=True,
        timeout=180,
        check=False,
    )
    if recovered.returncode:
        raise HarnessError("The documented owner recovery command failed")
    for method, path, body in (
        ("GET", "/api/v1/snapshot", None),
        ("POST", "/api/v1/auth/login", credentials),
    ):
        if browser.status(method, path, body) != 401:
            raise HarnessError("Owner recovery left the old session or password in use")
    browser.request("POST", "/api/v1/auth/login", {**credentials, "password": password})


def run_test(app_port: int | None) -> None:
    """Check a new fixture, then delete it. No other fixture can reach this cleanup."""
    stack = initialize(test=True, app_port=app_port, publisher=True, radios=True)
    try:
        stack.up()
        smoke(stack)
    finally:
        stack.down(volumes=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--test", action="store_true")
    parser.add_argument(
        "--empty", action="store_true", help="initialize without synthetic mesh data"
    )
    parser.add_argument(
        "--publisher", action="store_true", help="initialize with the Tailscale publisher"
    )
    parser.add_argument(
        "--radios", action="store_true", help="initialize with the search for radios"
    )
    parser.add_argument("--app-port", type=int, choices=range(1024, 65536), metavar="PORT")
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--volumes", action="store_true")
    parser.add_argument(
        "action",
        choices=[
            "init",
            "database-up",
            "build",
            "up",
            "down",
            "backup",
            "restore",
            "recover",
            "test",
            "config",
        ],
    )
    arguments = parser.parse_args()
    os.umask(0o077)
    try:
        if arguments.action == "init":
            if arguments.state is not None:
                raise HarnessError("Initialization always creates a new owned fixture project")
            stack = initialize(
                test=arguments.test,
                app_port=arguments.app_port,
                fixture_mode=not arguments.empty,
                publisher=arguments.publisher,
                radios=arguments.radios,
            )
            print(stack.directory)
            return
        if arguments.action == "test":
            if arguments.state is not None:
                raise HarnessError(
                    "The test creates its own fixture and deletes it. Run it without --state"
                )
            require_local_engine()
            exit_on_signals()
            run_test(arguments.app_port)
            return
        require_local_engine()
        if arguments.state is None:
            raise HarnessError("Select an initialized fixture with --state")
        stack = load(arguments.state)
        match arguments.action:
            case "database-up":
                stack.database_up()
                if stack.test:
                    configuration = stack.directory / "connection.json"
                    print(f"Fixture database ready; connection metadata: {configuration}")
                else:
                    print("Fixture database ready on its private network")
            case "build":
                stack.build()
                print("Fixture image built")
            case "up":
                stack.up()
                print(f"Fixture application: {stack.origin}")
            case "down":
                stack.down(volumes=arguments.volumes)
            case "backup":
                print(stack.backup())
            case "restore":
                if arguments.backup is None:
                    raise HarnessError("Select this fixture's backup with --backup")
                stack.restore(arguments.backup)
                print("Fixture restored, paused, and assigned a fresh event epoch")
            case "recover":
                stack.recover()
                print(f"Fixture application: {stack.origin}")
            case "config":
                stack.compose("config", "--quiet")
                print("Fixture Compose configuration is valid")
            case _:
                raise HarnessError("Unknown fixture operation")
    except (HarnessError, OSError, ValueError, subprocess.TimeoutExpired) as error:
        if isinstance(error, HarnessError):
            print(str(error), file=sys.stderr)
        else:
            print(
                "Fixture operation failed; inspect its private state and diagnostics",
                file=sys.stderr,
            )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
