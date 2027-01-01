"""Safety and failure-path tests that do not require Docker or a database."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import posixpath
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import Any, BinaryIO, cast
from unittest.mock import patch

from deploy.fixture import (
    DEPLOY,
    IMAGE_FIXTURE_LABEL,
    IMAGE_FIXTURE_VALUE,
    IMAGE_OWNER_LABEL,
    MARKER,
    ROOT,
    SHUTDOWN_SECONDS,
    TRANSIENT_TABLES,
    HarnessError,
    Stack,
    initialize,
    load,
    local_environment,
    main,
    private_json,
    provision_account_passwords,
    require_local_engine,
    serial_group,
)
from deploy.secret_files import ACCOUNT_PASSWORDS


def _dockerignore_regex(pattern: str) -> re.Pattern[str]:
    """Compile one cleaned .dockerignore pattern using moby/patternmatcher syntax."""
    parts = ["^"]
    index = 0
    length = len(pattern)
    while index < length:
        if pattern[index : index + 2] == "**":
            if index + 2 == length:
                parts.append(".*")
                index += 2
            elif pattern[index + 2] == "/":
                parts.append("(?:.+/)?")
                index += 3
            else:
                parts.append(".*")
                index += 2
        elif pattern[index] == "*":
            parts.append("[^/]*")
            index += 1
        elif pattern[index] == "?":
            parts.append("[^/]")
            index += 1
        else:
            parts.append(re.escape(pattern[index]))
            index += 1
    parts.append("$")
    return re.compile("".join(parts))


def _dockerignore_excluded(lines: list[str], relative_path: str) -> bool:
    """Evaluate .dockerignore rules with moby/patternmatcher parent-prefix semantics."""
    normalized = posixpath.normpath(relative_path.strip("/"))
    segments = normalized.split("/")
    prefixes = ["/".join(segments[: end + 1]) for end in range(len(segments))]
    rules: list[tuple[bool, re.Pattern[str]]] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        pattern = line[1:].strip() if negated else line
        pattern = pattern.strip("/")
        if not pattern:
            continue
        rules.append((negated, _dockerignore_regex(pattern)))
    excluded = False
    for negated, compiled in rules:
        if any(compiled.match(prefix) for prefix in prefixes):
            excluded = not negated
    return excluded


def _dockerfile_copy_sources(dockerfile: Path) -> list[str]:
    sources: list[str] = []
    for raw in dockerfile.read_text().splitlines():
        line = raw.strip()
        if not line.startswith("COPY "):
            continue
        tokens = line.split()[1:]
        if any(token.startswith("--from=") for token in tokens):
            continue
        paths = [token for token in tokens if not token.startswith("--")]
        sources.extend(paths[:-1])
    return sources


class FixtureSafetyTests(unittest.TestCase):
    def setUp(self) -> None:
        # Without Docker, a restore finds the image that an earlier start built.
        present = patch.object(Stack, "missing_image", return_value=False)
        present.start()
        self.addCleanup(present.stop)

    def restore_command(
        self, command: list[str], **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        if "pg_restore" in command:
            sql = cast(BinaryIO, kwargs["stdout"])
            self.assertEqual(os.fstat(sql.fileno()).st_nlink, 0)
            cursor = sql.tell()
            sql.seek(0)
            self.assertTrue(
                sql.read()
                == b"BEGIN;\nDROP SCHEMA IF EXISTS public CASCADE; CREATE SCHEMA public;\n",
                "Preparation must start with an explicit transaction and no commit",
            )
            sql.seek(cursor)
            sql.write(b"SELECT 42;\n")
            return subprocess.CompletedProcess([], 0)
        self.assertTrue("psql" in command, "Only the restore SQL executor may run")
        self.assertFalse("--single-transaction" in command)
        self.assertTrue("--tuples-only" in command and "--no-align" in command)
        contents = cast(BinaryIO, kwargs["stdin"]).read()
        match = re.search(rb"\nCOMMIT;\nSELECT '([0-9a-f]{64})';\n$", contents)
        self.assertTrue(
            match is not None, "Commit and acknowledgement must follow the full archive"
        )
        assert match is not None
        return subprocess.CompletedProcess([], 0, stdout=match[1] + b"\n")

    def make_backup(self, stack: Stack) -> Path:
        destination = stack.directory / "backups"
        destination.mkdir()
        backup = destination / "backup-test.dump"
        backup.write_bytes(b"PGDMP")
        private_json(
            backup.with_suffix(".json"),
            {
                "marker": MARKER,
                "project": stack.project,
                "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
            },
        )
        return backup

    def test_remote_docker_host_is_rejected(self) -> None:
        with (
            patch.dict(os.environ, {"DOCKER_HOST": "tcp://remote.example.test:2376"}, clear=True),
            self.assertRaises(HarnessError),
        ):
            require_local_engine()

    def test_selected_context_takes_precedence_over_docker_host(self) -> None:
        with (
            patch.dict(
                os.environ, {"DOCKER_CONTEXT": "remote", "DOCKER_HOST": "unix:///local"}, clear=True
            ),
            patch(
                "deploy.fixture.subprocess.run",
                return_value=subprocess.CompletedProcess([], 0, "ssh://remote.example.test"),
            ),
            self.assertRaises(HarnessError),
        ):
            require_local_engine()

    def test_secrets_are_private_files_and_not_environment_values(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("deploy.fixture.CACHE", Path(directory)):
                stack = initialize(test=True, app_port=4180)
                reloaded = load(stack.directory)
            self.assertEqual(reloaded, stack)
            passwords = {
                (stack.directory / "secrets" / name).read_text()
                for name in ("database_password", *ACCOUNT_PASSWORDS)
            }
            self.assertEqual(len(passwords), 4, "Database passwords must be independent")
            for name in (
                "database_password",
                *ACCOUNT_PASSWORDS,
                "setup_token",
                "fingerprint_key",
                "observation_fingerprint_key",
            ):
                path = stack.directory / "secrets" / name
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertNotIn(path.read_text().strip(), stack.environment.values())
            self.assertNotIn("PGPASSWORD", stack.environment)
            self.assertNotIn("POSTGRES_PASSWORD", stack.environment)
            fingerprint_key = base64.b64decode(
                (stack.directory / "secrets/fingerprint_key").read_text().strip(), validate=True
            )
            self.assertEqual(len(fingerprint_key), 32)
            self.assertTrue(
                fingerprint_key
                != base64.b64decode((stack.directory / "secrets/master_private_key").read_text()),
                "Secret fingerprint and master private keys must be independent",
            )
            observation_key = base64.b64decode(
                (stack.directory / "secrets/observation_fingerprint_key").read_text().strip(),
                validate=True,
            )
            self.assertEqual(len(observation_key), 32)
            for name in ("fingerprint_key", "master_private_key", "master_public_key"):
                other = base64.b64decode((stack.directory / "secrets" / name).read_text())
                self.assertTrue(observation_key != other, "Observation key must be independent")
            with patch.dict(os.environ, {"UNRELATED_API_TOKEN": "fictional-host-canary"}):
                self.assertNotIn("UNRELATED_API_TOKEN", stack.environment)

    def test_observation_key_is_mounted_only_by_connectors(self) -> None:
        document = (DEPLOY / "compose.yaml").read_text()
        shared, remainder = document.split("\nservices:\n", 1)
        services = remainder.split("\nnetworks:\n", 1)[0]
        blocks = {
            block.split(":", 1)[0]: block
            for block in re.split(r"(?m)^  (?=[a-z]+:$)", services)
            if block
        }
        self.assertEqual(set(blocks), {"database", "migrate", "app", "worker", "connectors"})
        self.assertNotIn("observation_fingerprint_key", shared)
        self.assertEqual(
            [name for name, block in blocks.items() if "observation_fingerprint_key" in block],
            ["connectors"],
        )
        self.assertIn(
            "BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE: /run/secrets/observation_fingerprint_key",
            blocks["connectors"],
        )
        self.assertIn(
            'BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID: "'
            '${BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID:-observation-v1}"',
            blocks["connectors"],
        )
        self.assertNotIn("BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE", blocks["connectors"])
        for overlay in DEPLOY.glob("compose.*.yaml"):
            self.assertNotIn("observation_fingerprint_key", overlay.read_text())

    def test_each_process_receives_only_its_own_database_password(self) -> None:
        shared, remainder = (DEPLOY / "compose.yaml").read_text().split("\nservices:\n", 1)
        services = remainder.split("\nnetworks:\n", 1)[0]
        self.assertNotIn("password", shared.lower())
        self.assertNotIn("DATABASE_USER", shared)
        for block in re.split(r"(?m)^  (?=[a-z]+:$)", services):
            name = block.split(":", 1)[0]
            named = set(re.findall(r"database_(?:[a-z]+_)?password", block))
            if name in {"app", "worker", "connectors"}:
                self.assertEqual(named, {f"database_{name}_password"})
                self.assertIn(f"BUNNY_UI_DATABASE_USER: bunnyui_{name}\n", block)
            elif name == "migrate":
                self.assertEqual(named, {"database_password", *ACCOUNT_PASSWORDS})
            elif name == "database":
                self.assertEqual(named, {"database_password"})
        for overlay in DEPLOY.glob("compose.*.yaml"):
            self.assertNotIn("DATABASE_USER", overlay.read_text())

    def test_the_publisher_holds_nothing_of_the_other_services(self) -> None:
        document = (DEPLOY / "compose.publisher.yaml").read_text()
        others, publisher = document.split("\n  publisher:\n")
        for word in ("secrets", "ports:", "devices:", "network_mode", "docker.sock", "DATABASE"):
            self.assertNotIn(word, publisher)
        self.assertIn("networks: [tailnet]", publisher)
        self.assertIn("/web:/run/bunnyui-web:ro", publisher)
        for hardening in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true"):
            self.assertIn(hardening, publisher)
        # The state holds the private key of each device, so no other service may see it.
        self.assertIn("/state:", publisher)
        self.assertNotIn("/state:", others)
        for path in (DEPLOY / "compose.yaml", *DEPLOY.glob("compose.*.yaml")):
            if path.name == "compose.install-publisher.yaml":
                self.assertNotIn("volumes:", path.read_text())
            elif path.name != "compose.publisher.yaml":
                self.assertNotIn("PUBLISHER", path.read_text())

    def test_the_publisher_is_a_part_of_a_fixture_only_on_request(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            plain = initialize(test=True, app_port=4180)
            named = initialize(test=True, app_port=4180, publisher=True)
            overlay = str(DEPLOY / "compose.publisher.yaml")
            self.assertNotIn(overlay, plain.command("up"))
            self.assertIn(overlay, load(named.directory).command("up"))
            self.assertEqual(len(plain.image_tags), 1)
            self.assertEqual(named.image_tags[1], f"bunny-ui-publisher:{named.project}")
            self.assertEqual((named.publisher / "state").stat().st_mode & 0o777, 0o700)

    def test_only_the_connectors_open_ports_and_only_usb_ones(self) -> None:
        document = (DEPLOY / "compose.radios.yaml").read_text()
        app, rest = document.split("\n  connectors:\n")
        connectors, finder = rest.split("\n  finder:\n")
        for word in ("secrets", "ports:", "devices:", "group_add", "docker.sock", "DATABASE"):
            self.assertNotIn(word, finder)
        self.assertNotIn("device_cgroup_rules", app + finder)
        self.assertEqual(re.findall(r'"c [^"]+"', connectors), ['"c 166:* rw"', '"c 188:* rw"'])
        self.assertNotIn("privileged", document)
        for hardening in ("read_only: true", "cap_drop: [ALL]", "no-new-privileges:true"):
            self.assertIn(hardening, finder)
        self.assertIn('user: "65534:${BUNNY_UI_GID:?}"', finder)
        # The mounts inside /dev hold the open terminals and the shared memory of the host.
        self.assertEqual(document.count("source: /dev\n"), 2)
        self.assertEqual(document.count("recursive: disabled"), 2)
        for path in (DEPLOY / "compose.yaml", *DEPLOY.glob("compose.*.yaml")):
            if path.name != "compose.radios.yaml":
                self.assertNotIn("source: /dev\n", path.read_text())
                self.assertNotIn("network_mode", path.read_text())

    def test_the_search_for_radios_is_a_part_of_a_fixture_only_on_request(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            plain = initialize(test=True, app_port=4180)
            named = initialize(test=True, app_port=4180, radios=True)
            overlay = str(DEPLOY / "compose.radios.yaml")
            self.assertNotIn(overlay, plain.command("up"))
            self.assertIn(overlay, load(named.directory).command("up"))
            self.assertEqual(named.finder.stat().st_mode & 0o777, 0o770)
            self.assertEqual(named.environment["BUNNY_UI_SERIAL_GID"], str(serial_group(0)))

    def test_the_publisher_image_contains_only_its_program(self) -> None:
        directory = ROOT / "publisher"
        lines = (directory / ".dockerignore").read_text().splitlines()
        for name in ("go.mod", "go.sum", "main.go", "name.go"):
            self.assertFalse(_dockerignore_excluded(lines, name), name)
        for name in (
            "publisher_test.go",
            "internal/tailnet/tailnet.go",
            "cmd/tailnet-simulator/main.go",
            "Dockerfile",
        ):
            self.assertTrue(_dockerignore_excluded(lines, name), name)

    def test_an_older_fixture_receives_the_missing_account_passwords(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            private = Path(directory)
            kept = private / ACCOUNT_PASSWORDS[0]
            kept.write_text("fixture-kept\n")
            provision_account_passwords(private)
            first = {name: (private / name).read_text() for name in ACCOUNT_PASSWORDS}
            self.assertEqual(first[ACCOUNT_PASSWORDS[0]], "fixture-kept\n")
            self.assertEqual(len(set(first.values())), 3)
            self.assertEqual((private / ACCOUNT_PASSWORDS[1]).stat().st_mode & 0o777, 0o600)
            provision_account_passwords(private)
            self.assertEqual(
                first, {name: (private / name).read_text() for name in ACCOUNT_PASSWORDS}
            )

    def test_state_requires_a_private_directory_and_a_regular_marker(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            stack = initialize(test=True, app_port=4180)
            stack.directory.chmod(0o770)
            with self.assertRaises(HarnessError):
                load(stack.directory)
            stack.directory.chmod(0o700)
            marker = stack.directory / "state.json"
            saved = marker.rename(stack.directory / "saved.json")
            marker.symlink_to(saved)
            with self.assertRaises(HarnessError):
                load(stack.directory)

    def test_state_cannot_select_an_unowned_project(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            stack = initialize(test=True, app_port=4180)
            state_file = stack.directory / "state.json"
            value = json.loads(state_file.read_text())
            value["project"] = "unrelated-existing-service"
            private_json(state_file, value)
            with self.assertRaises(HarnessError):
                load(stack.directory)

    def run_main(self, *arguments: str) -> tuple[list[tuple[Path, tuple[str, ...]]], str]:
        """Run a failing command line without Docker. Return its Compose calls and its message."""
        calls: list[tuple[Path, tuple[str, ...]]] = []

        def compose(stack: Stack, *command: str, timeout: int = 120) -> str:
            calls.append((stack.directory, command))
            if command[0] == "up":
                raise HarnessError("fictional startup failure")
            return ""

        with (
            patch("deploy.fixture.require_local_engine"),
            patch("deploy.fixture.exit_on_signals"),
            patch.object(Stack, "compose", compose),
            patch.object(Stack, "_remove_owned_image"),
            patch("sys.argv", ["fixture.py", *arguments]),
            patch("sys.stderr", io.StringIO()) as errors,
            self.assertRaises(SystemExit) as stopped,
        ):
            main()
        self.assertEqual(stopped.exception.code, 1)
        return calls, errors.getvalue()

    def test_the_test_action_never_touches_an_existing_profile(self) -> None:
        for test, pending in ((False, False), (True, False), (False, True)):
            with (
                self.subTest(test=test, pending=pending),
                tempfile.TemporaryDirectory() as directory,
                patch("deploy.fixture.CACHE", Path(directory)),
            ):
                stack = initialize(test=test, app_port=4180)
                if pending:
                    private_json(stack.restore_pending, {"marker": MARKER})
                calls, message = self.run_main("--state", str(stack.directory), "test")
                self.assertEqual(calls, [])
                self.assertIn("without --state", message)
                self.assertEqual(list(Path(directory).iterdir()), [stack.directory])

    def test_a_failed_test_removes_only_the_profile_that_it_created(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            existing = initialize(test=False, app_port=4180)
            calls, message = self.run_main("test")
            [created] = set(Path(directory).iterdir()) - {existing.directory}
            self.assertEqual({path for path, _ in calls}, {created})
            self.assertEqual(
                calls[-1][1],
                ("down", "--remove-orphans", "--timeout", SHUTDOWN_SECONDS, "--volumes"),
            )
            self.assertIn("fictional startup failure", message)

    def recover(self, exit_code: int) -> tuple[list[tuple[str, ...]], list[str]]:
        """Recover the owner without Docker. Return the Compose calls and the one-off command."""
        calls: list[tuple[str, ...]] = []
        commands: list[list[str]] = []

        def compose(stack: Stack, *command: str, timeout: int = 120) -> str:
            calls.append(command)
            return ""

        def run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
            self.assertEqual(calls[-1][0], "stop", "Recovery must run while the app is stopped")
            with self.assertRaises(HarnessError):
                stack.up(build=False)
            commands.append(command)
            return subprocess.CompletedProcess(command, exit_code)

        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, False, os.getuid(), os.getgid()
            )
            with (
                patch.object(Stack, "compose", compose),
                patch("deploy.fixture.subprocess.run", side_effect=run),
            ):
                if exit_code:
                    with self.assertRaises(HarnessError):
                        stack.recover()
                else:
                    stack.recover()
        [command] = commands
        return calls, command

    def test_recovery_uses_the_account_of_the_app_and_starts_the_app_again(self) -> None:
        calls, command = self.recover(0)
        self.assertEqual([call[0] for call in calls], ["up", "stop", "up"])
        self.assertEqual((calls[0][-1], calls[1][-1], calls[2][-1]), ("database", "app", "app"))
        self.assertEqual(command[-2:], ["app", "recover"])
        self.assertIn("--rm", command)
        self.assertNotIn("--service-ports", command)

    def test_a_failed_recovery_leaves_the_app_stopped(self) -> None:
        calls, _command = self.recover(1)
        self.assertEqual([call[0] for call in calls], ["up", "stop"])

    def test_recovery_waits_for_a_pending_restore(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, False, os.getuid(), os.getgid()
            )
            private_json(stack.restore_pending, {"marker": MARKER})
            with patch.object(Stack, "compose") as compose, self.assertRaises(HarnessError):
                stack.recover()
            compose.assert_not_called()

    def test_failed_backup_removes_partial_archive(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            with (
                patch(
                    "deploy.fixture.subprocess.run", return_value=subprocess.CompletedProcess([], 1)
                ),
                self.assertRaises(HarnessError),
            ):
                stack.backup()
            self.assertEqual(list((Path(directory) / "backups").iterdir()), [])

    def test_quick_install_backup_omits_all_transient_table_data(self) -> None:
        installer = (DEPLOY / "compose.sh").read_text()
        excluded = re.findall(r"--exclude-table-data=public\.(\w+)", installer)
        self.assertCountEqual(excluded, TRANSIENT_TABLES)

    def test_backup_leaves_out_text_that_waits_to_be_processed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )

            def dump(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                self.assertIn("--schema=public", command)
                for table in ("rule_message_input", "message_input", "radio_command_text"):
                    self.assertIn(f"--exclude-table-data=public.{table}", command)
                kwargs["stdout"].write(b"PGDMP")
                kwargs["stdout"].flush()
                return subprocess.CompletedProcess(command, 0, stderr=b"")

            with patch("deploy.fixture.subprocess.run", side_effect=dump) as run:
                stack.backup()
            run.assert_called_once()

    def test_a_backup_with_a_readable_secret_is_refused(self) -> None:
        secret = "sk-or-v1-" + "f1c7" * 16
        value = secret.encode()
        row = b"COPY public.analysis_settings (id, secret_ciphertext) FROM stdin;\n1\t%s\n\\.\n"
        empty = b"COPY public.analysis_settings (id, secret_ciphertext) FROM stdin;\n\\.\n"
        cases = (
            (row % b"\\\\x00ff", None),
            (row % value, "readable form"),
            (row % value.hex().encode(), "readable form"),
            (row % base64.b64encode(value), "readable form"),
            # Without its row, the search would prove nothing.
            (empty, "lacks the table"),
            (b"", "lacks the table"),
        )
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = stack.directory / "backup.dump"
            backup.write_bytes(b"archive")
            for contents, reason in cases:

                def unpack(
                    command: list[str], contents: bytes = contents, **kwargs: Any
                ) -> subprocess.CompletedProcess[bytes]:
                    self.assertTrue("pg_restore" in command, "Only the archive may be read")
                    self.assertFalse(any("--dbname" in part for part in command))
                    kwargs["stdout"].write(contents)
                    return subprocess.CompletedProcess(command, 0)

                with patch("deploy.fixture.subprocess.run", side_effect=unpack):
                    if reason is None:
                        stack.require_sealed(backup, secret, "analysis_settings")
                        continue
                    with self.assertRaisesRegex(HarnessError, reason):
                        stack.require_sealed(backup, secret, "analysis_settings")

    def test_restore_rejects_other_projects_before_stopping_services(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            foreign = Path(directory) / "foreign.dump"
            foreign.write_bytes(b"PGDMP")
            with patch.object(Stack, "compose") as compose:
                with self.assertRaises(HarnessError):
                    stack.restore(foreign)
                compose.assert_not_called()

    def test_failed_restore_keeps_application_roles_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            destination = Path(directory) / "backups"
            destination.mkdir()
            backup = destination / "backup-test.dump"
            backup.write_bytes(b"PGDMP")
            private_json(
                backup.with_suffix(".json"),
                {
                    "marker": MARKER,
                    "project": stack.project,
                    "sha256": hashlib.sha256(backup.read_bytes()).hexdigest(),
                },
            )
            with patch.object(Stack, "compose", return_value="") as compose:
                with (
                    patch(
                        "deploy.fixture.subprocess.run",
                        return_value=subprocess.CompletedProcess([], 1),
                    ),
                    self.assertRaises(HarnessError),
                ):
                    stack.restore(backup)
                self.assertEqual(
                    [call.args for call in compose.call_args_list],
                    [
                        ("up", "--detach", "--wait", "--wait-timeout", "90", "database"),
                        ("stop", "--timeout", SHUTDOWN_SECONDS, "app", "worker", "connectors"),
                    ],
                )
                self.assertTrue(stack.restore_pending.exists())
                with self.assertRaises(HarnessError):
                    stack.up()
                self.assertEqual(compose.call_count, 2)

    def test_archive_preparation_failure_never_runs_database_replacement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            operations: list[str] = []
            database_commands: list[str] = []

            def compose(*arguments: str) -> str:
                operations.append(arguments[0])
                return ""

            def prepare(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                self.assertTrue("pg_restore" in command, "Only archive preparation may run")
                self.assertFalse("--dbname=bunnyui" in command)
                self.assertTrue("--file=-" in command)
                database_commands.append("prepare")
                return subprocess.CompletedProcess([], 1, stderr=b"Fictional archive failure")

            with (
                patch.object(Stack, "compose", side_effect=compose),
                patch("deploy.fixture.subprocess.run", side_effect=prepare),
                self.assertRaises(HarnessError),
            ):
                stack.restore(backup)
            self.assertEqual(operations, ["up", "stop"])
            self.assertEqual(database_commands, ["prepare"])
            self.assertTrue(stack.restore_pending.exists())
            diagnostics = list(stack.directory.glob("restore-failure-*.log"))
            self.assertEqual(len(diagnostics), 1)
            self.assertEqual(diagnostics[0].stat().st_mode & 0o777, 0o600)
            self.assertEqual(diagnostics[0].read_bytes(), b"Fictional archive failure")

    def test_sql_execution_failure_preserves_guard_and_cannot_finalize(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            operations: list[str] = []
            phases: list[str] = []

            def compose(*arguments: str) -> str:
                operations.append(arguments[0])
                return ""

            def restore(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                if "pg_restore" in command:
                    phases.append("prepare")
                    sql = cast(BinaryIO, kwargs["stdout"])
                    self.assertEqual(os.fstat(sql.fileno()).st_mode & 0o777, 0o600)
                    sql.write(b"SELECT 42;\n")
                    return subprocess.CompletedProcess([], 0)
                self.assertTrue("psql" in command, "Only the prepared SQL executor may run")
                phases.append("execute")
                self.assertFalse("--single-transaction" in command)
                self.assertTrue("--set=ON_ERROR_STOP=1" in command)
                self.assertTrue("--no-psqlrc" in command)
                contents = cast(BinaryIO, kwargs["stdin"]).read()
                self.assertTrue(
                    contents.startswith(b"BEGIN;\nDROP SCHEMA IF EXISTS public CASCADE;")
                )
                self.assertTrue(b"SELECT 42;\n\nCOMMIT;\nSELECT '" in contents)
                self.assertTrue(stack.restore_pending.exists())
                return subprocess.CompletedProcess([], 3, stderr=b"Fictional SQL failure")

            with (
                patch.object(Stack, "compose", side_effect=compose),
                patch("deploy.fixture.subprocess.run", side_effect=restore),
                self.assertRaises(HarnessError),
            ):
                stack.restore(backup)
            self.assertEqual(phases, ["prepare", "execute"])
            self.assertEqual(operations, ["up", "stop"])
            self.assertTrue(stack.restore_pending.exists())
            with patch.object(Stack, "compose") as command:
                with self.assertRaises(HarnessError):
                    stack.up(build=False)
                self.assertEqual(command.call_count, 0)

    def test_clean_eof_at_statement_boundaries_never_finalizes_without_acknowledgement(
        self,
    ) -> None:
        for cutoff in ("after_begin", "after_schema", "after_archive", "after_commit"):
            with self.subTest(cutoff=cutoff), tempfile.TemporaryDirectory() as directory:
                stack = Stack(
                    Path(directory),
                    "bunny-ui-m1-0123456789ab",
                    4180,
                    True,
                    os.getuid(),
                    os.getgid(),
                )
                backup = self.make_backup(stack)
                operations: list[str] = []

                def compose(*arguments: str, _operations: list[str] = operations) -> str:
                    _operations.append(arguments[0])
                    return ""

                def truncated(
                    command: list[str], *, _cutoff: str = cutoff, **kwargs: Any
                ) -> subprocess.CompletedProcess[bytes]:
                    if "pg_restore" in command:
                        return self.restore_command(command, **kwargs)
                    contents = cast(BinaryIO, kwargs["stdin"]).read()
                    boundaries = {
                        "after_begin": contents.index(b"DROP SCHEMA"),
                        "after_schema": contents.index(b"SELECT 42;"),
                        "after_archive": contents.index(b"\nCOMMIT;"),
                        "after_commit": contents.index(b"\nSELECT '") + 1,
                    }
                    fragment = contents[: boundaries[_cutoff]]
                    self.assertTrue(fragment.endswith(b";\n"))
                    if _cutoff != "after_commit":
                        self.assertFalse(b"COMMIT;" in fragment)
                    # psql can exit zero on EOF. Its status alone is not completion.
                    return subprocess.CompletedProcess([], 0, stdout=b"", stderr=b"")

                with (
                    patch.object(Stack, "compose", side_effect=compose),
                    patch("deploy.fixture.subprocess.run", side_effect=truncated),
                    self.assertRaises(HarnessError),
                ):
                    stack.restore(backup)
                self.assertEqual(operations, ["up", "stop"])
                self.assertTrue(stack.restore_pending.exists())

    def test_embedded_completion_text_is_not_an_exact_acknowledgement(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)

            def embedded(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                if "pg_restore" in command:
                    return self.restore_command(command, **kwargs)
                success = self.restore_command(command, **kwargs)
                assert success.stdout is not None
                return subprocess.CompletedProcess(
                    [], 0, stdout=b"untrusted prefix " + success.stdout, stderr=b""
                )

            with (
                patch.object(Stack, "compose", return_value=""),
                patch("deploy.fixture.subprocess.run", side_effect=embedded),
                self.assertRaises(HarnessError),
            ):
                stack.restore(backup)
            self.assertTrue(stack.restore_pending.exists())

    def test_restore_local_environment_excludes_host_database_and_app_settings(self) -> None:
        excluded = {
            "PGPASSWORD",
            "PGHOST",
            "PGSERVICE",
            "PGOPTIONS",
            "DATABASE_URL",
            "BUNNY_UI_TEST_DATABASE_CONFIG",
            "UNRELATED_API_TOKEN",
        }
        settings = {**dict.fromkeys(excluded, "fictional-host-setting"), "TMPDIR": "/tmp/fixture"}
        with patch.dict(os.environ, settings):
            environment = local_environment()
        self.assertFalse(bool(excluded.intersection(environment)))
        self.assertEqual(environment["TMPDIR"], settings["TMPDIR"])

    def test_restore_finalization_failure_blocks_start_and_retry_finishes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            operations: list[str] = []
            fail_finalization = True

            def compose(*arguments: str, timeout: int = 120) -> str:
                nonlocal fail_finalization
                operation = arguments[-1] if arguments[0] == "run" else arguments[0]
                operations.append(operation)
                if arguments[-1] != "database":
                    self.assertEqual(stack.restore_pending.exists(), operation != "up")
                if operation == "restored" and fail_finalization:
                    fail_finalization = False
                    raise HarnessError("Injected restore finalization failure")
                return ""

            with (
                patch.object(Stack, "compose", side_effect=compose) as command,
                patch("deploy.fixture.subprocess.run", side_effect=self.restore_command) as restore,
            ):
                with self.assertRaises(HarnessError):
                    stack.restore(backup)
                self.assertEqual(operations, ["up", "stop", "migrate", "restored"])
                self.assertEqual(stack.restore_pending.stat().st_mode & 0o777, 0o600)
                self.assertEqual(stack.directory.stat().st_mode & 0o777, 0o700)
                count = command.call_count
                with self.assertRaises(HarnessError):
                    stack.up()
                self.assertEqual(command.call_count, count)
                stack.restore(backup)
                self.assertEqual(restore.call_count, 4)
                self.assertEqual(
                    operations,
                    [
                        "up",
                        "stop",
                        "migrate",
                        "restored",
                        "up",
                        "stop",
                        "migrate",
                        "restored",
                        "up",
                    ],
                )
                self.assertFalse(stack.restore_pending.exists())

    def test_interruption_after_database_restore_blocks_start_after_reload(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
        ):
            stack = initialize(test=True, app_port=4180)
            backup = self.make_backup(stack)

            def compose(*arguments: str, timeout: int = 120) -> str:
                if arguments[-1] == "migrate":
                    raise KeyboardInterrupt
                return ""

            with (
                patch.object(Stack, "compose", side_effect=compose) as command,
                patch("deploy.fixture.subprocess.run", side_effect=self.restore_command) as restore,
                self.assertRaises(KeyboardInterrupt),
            ):
                stack.restore(backup)
            self.assertEqual(restore.call_count, 2)
            self.assertEqual(
                [call.args[0] for call in command.call_args_list], ["up", "stop", "run"]
            )
            recovered = load(stack.directory)
            with patch.object(Stack, "compose") as command:
                with self.assertRaises(HarnessError):
                    recovered.up()
                command.assert_not_called()

    def test_restore_builds_a_missing_image_before_the_marker_blocks_startup(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            calls: list[str] = []

            def compose(*arguments: str, timeout: int = 120) -> str:
                calls.append(arguments[0])
                self.assertEqual(stack.restore_pending.exists(), arguments[0] in {"stop", "run"})
                return ""

            with (
                patch.object(Stack, "missing_image", return_value=True),
                patch.object(Stack, "compose", side_effect=compose),
                patch("deploy.fixture.subprocess.run", side_effect=self.restore_command),
            ):
                stack.restore(backup)
            self.assertEqual(calls, ["build", "up", "stop", "run", "run", "up"])

    def test_a_failed_build_leaves_the_database_and_startup_alone(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            with (
                patch.object(Stack, "missing_image", return_value=True),
                patch.object(Stack, "compose", side_effect=HarnessError("Build failed")) as command,
                self.assertRaises(HarnessError),
            ):
                stack.restore(backup)
            command.assert_called_once()
            self.assertFalse(stack.restore_pending.exists())

    def test_a_pending_restore_allows_a_build_but_no_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            private_json(stack.restore_pending, {"marker": MARKER})
            with patch.object(Stack, "compose") as command:
                stack.build()
            self.assertEqual([call.args for call in command.call_args_list], [("build", "app")])
            self.assertTrue(stack.restore_pending.exists())

    def test_the_health_check_ignores_the_temporary_server_of_the_first_start(self) -> None:
        # That server listens on the socket alone, so only a TCP probe waits for the real one.
        contents = (DEPLOY / "compose.yaml").read_text()
        [probe] = re.findall(r"test: \[CMD-SHELL, \".* && pg_isready (.*)\"\]", contents)
        self.assertIn("--host=127.0.0.1", probe)

    def test_migration_failure_keeps_pending_marker_and_does_not_finalize(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            with (
                patch.object(
                    Stack, "compose", side_effect=["", "", HarnessError("Migration failed")]
                ) as command,
                patch("deploy.fixture.subprocess.run", side_effect=self.restore_command),
                self.assertRaises(HarnessError),
            ):
                stack.restore(backup)
            self.assertEqual(command.call_count, 3)
            self.assertEqual(
                command.call_args.args, ("run", "--rm", "--no-deps", "migrate", "migrate")
            )
            self.assertTrue(stack.restore_pending.exists())

    def test_pending_marker_is_synced_before_database_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            events: list[str] = []
            fsync = os.fsync
            replace = os.replace

            def synced(descriptor: int) -> None:
                events.append(
                    "directory-sync" if stat.S_ISDIR(os.fstat(descriptor).st_mode) else "file-sync"
                )
                fsync(descriptor)

            def replaced(source: Path, destination: Path) -> None:
                events.append("rename")
                replace(source, destination)

            def restored(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
                self.assertEqual(events[:3], ["file-sync", "rename", "directory-sync"])
                self.assertTrue(stack.restore_pending.exists())
                events.append("database-restore" if "psql" in command else "archive-prepare")
                return self.restore_command(command, **kwargs)

            with (
                patch.object(Stack, "compose", return_value=""),
                patch("deploy.fixture.os.fsync", side_effect=synced),
                patch("deploy.fixture.os.replace", side_effect=replaced),
                patch("deploy.fixture.subprocess.run", side_effect=restored),
            ):
                stack.restore(backup)
            self.assertEqual(
                events,
                [
                    "file-sync",
                    "rename",
                    "directory-sync",
                    "archive-prepare",
                    "database-restore",
                    "directory-sync",
                ],
            )

    def test_marker_directory_sync_failure_leaves_guard_without_touching_database(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            backup = self.make_backup(stack)
            with (
                patch.object(Stack, "compose") as command,
                patch("deploy.fixture.subprocess.run") as restore,
                patch(
                    "deploy.fixture.os.fsync", side_effect=[None, OSError("Injected sync failure")]
                ),
                self.assertRaises(OSError),
            ):
                stack.restore(backup)
            command.assert_called_once_with(
                "up", "--detach", "--wait", "--wait-timeout", "90", "database"
            )
            restore.assert_not_called()
            self.assertTrue(stack.restore_pending.exists())
            self.assertEqual(list(stack.directory.glob(".restore-pending-*")), [])
            with self.assertRaises(HarnessError):
                stack.up()

    def test_pending_restore_during_build_prevents_application_start(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )

            def started_build(*arguments: str, timeout: int = 120) -> str:
                self.assertEqual(arguments, ("build", "app"))
                private_json(stack.restore_pending, {"marker": MARKER})
                return ""

            with (
                patch.object(Stack, "compose", side_effect=started_build) as command,
                self.assertRaises(HarnessError),
            ):
                stack.up()
            command.assert_called_once()

    def test_startup_and_restore_are_mutually_exclusive_for_the_same_project(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            competing = Stack(
                stack.directory, stack.project, stack.app_port, stack.test, stack.uid, stack.gid
            )
            backup = self.make_backup(stack)
            with patch.object(Stack, "compose", return_value="") as command:
                with stack.operation_lock():
                    self.assertFalse(stack.restore_pending.exists())
                    with self.assertRaises(HarnessError):
                        competing.up(build=False)
                    with self.assertRaises(HarnessError):
                        competing.restore(backup)
                    with self.assertRaises(HarnessError):
                        competing.database_up()
                    with self.assertRaises(HarnessError):
                        competing.down(volumes=True)
                    command.assert_not_called()
                competing.up(build=False)
                command.assert_called_once()
            self.assertEqual((stack.directory / "operation.lock").stat().st_mode & 0o777, 0o600)

    def test_backup_rejects_pending_restore_and_active_operation_lock_without_subprocess(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stack = Stack(
                Path(directory), "bunny-ui-m1-0123456789ab", 4180, True, os.getuid(), os.getgid()
            )
            competing = Stack(
                stack.directory, stack.project, stack.app_port, stack.test, stack.uid, stack.gid
            )
            with patch("deploy.fixture.subprocess.run") as run:
                private_json(stack.restore_pending, {"marker": MARKER})
                with self.assertRaises(HarnessError):
                    stack.backup()
                run.assert_not_called()
                self.assertFalse((stack.directory / "backups").exists())
                stack.restore_pending.unlink()
                with stack.operation_lock(), self.assertRaises(HarnessError):
                    competing.backup()
                run.assert_not_called()
                self.assertFalse((stack.directory / "backups").exists())

    def test_down_with_volumes_removes_only_verified_owned_image_tag(self) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
            patch("deploy.fixture.require_local_engine") as local_guard,
        ):
            stack = initialize(test=True, app_port=4180)
            tag = f"bunny-ui-fixture:{stack.project}"
            docker_calls: list[list[str]] = []

            def fake_docker(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                docker_calls.append(command)
                if command[:3] == ["docker", "container", "ls"]:
                    return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
                if command[:3] == ["docker", "image", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout="sha256:abc123\n", stderr=""
                    )
                if command[:3] == ["docker", "image", "inspect"]:
                    metadata = [
                        {
                            "RepoTags": [tag],
                            "Config": {
                                "Labels": {
                                    IMAGE_OWNER_LABEL: stack.project,
                                    IMAGE_FIXTURE_LABEL: IMAGE_FIXTURE_VALUE,
                                }
                            },
                        }
                    ]
                    return subprocess.CompletedProcess(
                        command, 0, stdout=json.dumps(metadata), stderr=""
                    )
                if command[:3] == ["docker", "image", "rm"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout=f"Untagged: {tag}\n", stderr=""
                    )
                raise AssertionError(f"Unexpected Docker call: {command}")

            with (
                patch.object(Stack, "compose", return_value="") as compose,
                patch("deploy.fixture.subprocess.run", side_effect=fake_docker),
            ):
                stack.down(volumes=False)
                self.assertEqual(docker_calls, [])
                stack.down(volumes=True)

            compose.assert_any_call("down", "--remove-orphans", "--timeout", SHUTDOWN_SECONDS)
            compose.assert_any_call(
                "down", "--remove-orphans", "--timeout", SHUTDOWN_SECONDS, "--volumes"
            )
            self.assertGreaterEqual(local_guard.call_count, 1)
            self.assertIn(["docker", "image", "rm", tag], docker_calls)
            for call in docker_calls:
                self.assertNotIn("prune", call)
                self.assertNotIn("--force", call)
                self.assertNotIn("-f", call)
                self.assertNotIn("sha256:abc123", call)

    def test_down_with_volumes_handles_absent_image_active_services_and_wrong_labels(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as directory,
            patch("deploy.fixture.CACHE", Path(directory)),
            patch("deploy.fixture.require_local_engine"),
        ):
            stack = initialize(test=True, app_port=4180)
            tag = f"bunny-ui-fixture:{stack.project}"

            # Database-only cleanup with no built image must succeed without error.
            def no_image(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
                self.assertNotEqual(command[:3], ["docker", "image", "rm"])
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch.object(Stack, "compose", return_value=""),
                patch("deploy.fixture.subprocess.run", side_effect=no_image),
            ):
                stack.down(volumes=True)

            # Active owned or ancestor containers prevent deleting a reused image.
            def active_container(
                command: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                self.assertNotEqual(command[:3], ["docker", "image", "rm"])
                if command[:3] == ["docker", "container", "ls"] and f"ancestor={tag}" in command:
                    return subprocess.CompletedProcess(
                        command, 0, stdout="deadbeef1234\n", stderr=""
                    )
                return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

            with (
                patch.object(Stack, "compose", return_value=""),
                patch("deploy.fixture.subprocess.run", side_effect=active_container),
            ):
                stack.down(volumes=True)

            # Missing or foreign image labels must refuse removal.
            def foreign_labels(
                command: list[str], **kwargs: Any
            ) -> subprocess.CompletedProcess[str]:
                if command[:3] == ["docker", "container", "ls"]:
                    return subprocess.CompletedProcess(command, 0, stdout="", stderr="")
                if command[:3] == ["docker", "image", "ls"]:
                    return subprocess.CompletedProcess(
                        command, 0, stdout="sha256:abc123\n", stderr=""
                    )
                if command[:3] == ["docker", "image", "inspect"]:
                    metadata = [
                        {
                            "RepoTags": [tag],
                            "Config": {"Labels": {IMAGE_OWNER_LABEL: "other-project"}},
                        }
                    ]
                    return subprocess.CompletedProcess(
                        command, 0, stdout=json.dumps(metadata), stderr=""
                    )
                raise AssertionError(f"Must not remove foreign image: {command}")

            with (
                patch.object(Stack, "compose", return_value=""),
                patch("deploy.fixture.subprocess.run", side_effect=foreign_labels),
                self.assertRaises(HarnessError),
            ):
                stack.down(volumes=True)

    def test_image_pins_match_their_record_and_serve_every_platform(self) -> None:
        record = cast(dict[str, Any], json.loads((ROOT / "deploy/images.json").read_text()))
        entries = [record[name] for name in ("python", "node", "go", "postgres", "uv")]
        for entry in entries:
            self.assertEqual(list(entry["manifests"]), record["platforms"])
        used: set[str] = set()
        for name in ("deploy/Dockerfile", "publisher/Dockerfile", "deploy/compose.yaml"):
            text = (ROOT / name).read_text()
            used.update(re.findall(r"[\w./-]+@sha256:[0-9a-f]{64}", text))
        self.assertEqual(used, {entry["image"] for entry in entries})
        # Docker picks the image for the processor of the computer.
        for path in (ROOT / "deploy").glob("compose*.yaml"):
            self.assertNotIn("platform:", path.read_text(), path.name)

    def test_dockerignore_allowlist_covers_dockerfile_inputs_without_parent_leaks(self) -> None:
        # Confirm our evaluator models Docker parent-directory matching accurately.
        self.assertFalse(
            _dockerignore_excluded(
                ["**", "!contracts/", "!contracts/foundation-client/types.gen.ts"],
                "contracts/unrelated.md",
            )
        )
        lines = (ROOT / ".dockerignore").read_text().splitlines()
        copy_sources = _dockerfile_copy_sources(ROOT / "deploy/Dockerfile")
        self.assertTrue(copy_sources)
        for source in copy_sources:
            self.assertTrue((ROOT / source).exists(), f"Missing Dockerfile COPY input: {source}")
            self.assertFalse(
                _dockerignore_excluded(lines, source),
                f"Dockerfile COPY input excluded by .dockerignore: {source}",
            )
        must_include = [
            "deploy/Dockerfile",
            "package.json",
            "package-lock.json",
            "pyproject.toml",
            "uv.lock",
            "apps/web/src/App.svelte",
            "contracts/foundation-client/types.gen.ts",
            "backend/src/bunnyui/runtime/http_health.py",
            "backend/migrations/env.py",
            "plugins/fixture/bunnyui_fixture/__init__.py",
            "plugins/meshtastic/bunnyui_meshtastic/codec.py",
            "plugins/meshtastic_mqtt/bunnyui_meshtastic_mqtt/decoder.py",
            "plugins/meshtastic_direct/bunnyui_meshtastic_direct/transport.py",
            "plugins/radio_io/bunnyui_radio_io/streams.py",
            "plugins/meshcore/bunnyui_meshcore/transport.py",
            "apps/web/index.html",
        ]
        for relative in must_include:
            self.assertFalse(
                _dockerignore_excluded(lines, relative),
                f"Required build input excluded: {relative}",
            )
        must_exclude = [
            "backend/tests/runtime/test_cli.py",
            "backend/README.md",
            "docs/unrelated.md",
            "docs/design/system/README.md",
            "docs/design/system/tokens.json",
            "docs/architecture/runtime-and-operations.md",
            "deploy/fixture.py",
            "deploy/compose.yaml",
            "contracts/other/client.ts",
            "apps/other/index.ts",
            "plugins/other/plugin.py",
            "scripts/check_boundaries.py",
            "experiments/protocol/src/bunnyui_protocol_spike/__init__.py",
            ".cache/bunny-ui/deploy/state.json",
            "apps/web/node_modules/pkg/index.js",
            "apps/web/dist/index.html",
            "apps/web/.env.local",
            "backend/src/bunnyui/__pycache__/app.cpython-314.pyc",
            "backend/src/secrets/private.key",
            "backend/src/bunnyui/local.sqlite3",
            "backend/src/bunnyui/local.sqlite3-journal",
            "plugins/fixture/debug.log",
            "plugins/meshtastic/fixtures/firmware-2.8.3-normal.bin",
            "plugins/fixture/backups/test.dump",
            "plugins/meshtastic_mqtt/.cache/spool.sqlite",
        ]
        for relative in must_exclude:
            self.assertTrue(
                _dockerignore_excluded(lines, relative),
                f"Unrelated or private path leaked into build context: {relative}",
            )


if __name__ == "__main__":
    unittest.main()
