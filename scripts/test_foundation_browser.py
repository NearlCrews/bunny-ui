"""Run browser acceptance against a uniquely owned, compiled Docker fixture."""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
# The full Chromium suite runs on one worker against shared fixture state.
BROWSER_LIMIT_SECONDS = 2400
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend/src"))
sys.path.insert(0, str(ROOT / "plugins/fixture"))

from bunnyui.storage.database import Database  # noqa: E402

from deploy.fixture import (  # noqa: E402
    HarnessError,
    Stack,
    initialize,
    load,
    local_environment,
    private_json,
    require_local_engine,
)
from deploy.processes import exit_on_signals  # noqa: E402


def fixture_database(state: Path) -> Database:
    from sqlalchemy.engine import URL

    stack = load(state)
    metadata = json.loads((stack.directory / "connection.json").read_text())
    if (
        not stack.test
        or metadata.get("fixture_only") is not True
        or metadata.get("project") != stack.project
        or metadata.get("host") != "127.0.0.1"
        or metadata.get("name") != "bunnyui"
    ):
        raise HarnessError("State injection requires the owned isolated browser fixture")
    password_file = Path(metadata["password_file"]).resolve()
    if password_file != (stack.directory / "secrets/database_password").resolve():
        raise HarnessError("Fixture database secret path does not match its state")
    return Database(
        URL.create(
            "postgresql+psycopg",
            username=metadata["user"],
            password=password_file.read_text().strip(),
            host="127.0.0.1",
            port=metadata["port"],
            database="bunnyui",
        )
    )


def install_scale(state: Path) -> None:
    from bunnyui.storage.observations import PostgresObservationRepository
    from bunnyui_fixture.scale import scale_batch

    database = fixture_database(state)
    try:
        PostgresObservationRepository(database).submit_fixture(
            scale_batch(), "bunnyui.browser:scale:v1"
        )
    finally:
        database.dispose()


def expire_session(state: Path, session_id: str) -> None:
    from bunnyui.storage.auth_tables import SessionRow
    from sqlalchemy import update

    UUID(session_id)
    database = fixture_database(state)
    try:
        with database.session() as session:
            changed = session.execute(
                update(SessionRow)
                .where(SessionRow.id == session_id)
                .values(expires_at=datetime.now(UTC) - timedelta(seconds=1))
                .returning(SessionRow.id)
            ).scalar_one_or_none()
            if changed is None:
                raise HarnessError("Fixture browser session was not found")
    finally:
        database.dispose()


def redact(value: str, private_values: tuple[str, ...]) -> str:
    for private in private_values:
        value = value.replace(private, "[fixture secret redacted]")
    return re.sub(r"ht_(?:api|ses)_[a-zA-Z0-9_-]+", "[opaque token redacted]", value)


def report(stack: Stack, output: str, private_values: tuple[str, ...]) -> None:
    sanitized = redact(output, private_values)
    (stack.directory / "browser.log").write_text(sanitized)
    print(sanitized, end="", flush=True)


def run(test_files: tuple[str, ...] = ()) -> int:
    for name in test_files:
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]*\.spec\.ts", name)
            or not (ROOT / "tests/foundation" / name).is_file()
        ):
            raise HarnessError("Focused browser tests must name existing foundation spec files")
    require_local_engine()
    stack = initialize(test=True, app_port=None)
    password = secrets.token_urlsafe(32)
    password_file = stack.directory / "secrets/browser_password"
    password_file.write_text(password + "\n")
    os.chmod(password_file, 0o600)
    private_json(
        stack.directory / "browser.json",
        {
            "fixture_only": True,
            "project": stack.project,
            "origin": stack.origin,
            "username": "foundation-browser",
            "password_file": str(password_file),
            "setup_token_file": str(stack.directory / "secrets/setup_token"),
        },
    )
    output = stack.directory / "browser-results"
    output.mkdir(mode=0o700)
    private_values = (password, (stack.directory / "secrets/setup_token").read_text().strip())
    groups: list[tuple[str, ...]] = [()]
    if test_files:
        workspace = tuple(
            name for name in dict.fromkeys(test_files) if name != "foundation.spec.ts"
        )
        groups = [("--project=workspace", *workspace) if workspace else ("--project=bootstrap",)]
        if "mesh.spec.ts" in test_files:
            groups.append(("--project=scale", "--no-deps", "mesh.spec.ts"))
    log: list[str] = []
    print(f"Owned compiled-browser fixture: {stack.directory}", flush=True)
    try:
        stack.database_up()
        stack.up()
        for group in groups:
            result = subprocess.run(
                [
                    str(ROOT / "node_modules/.bin/playwright"),
                    "test",
                    "--config",
                    "playwright.foundation.config.ts",
                    *group,
                ],
                cwd=ROOT,
                env={
                    **local_environment(),
                    "BUNNY_UI_BROWSER_STATE": str(stack.directory),
                    "BUNNY_UI_BROWSER_PYTHON": sys.executable,
                },
                capture_output=True,
                text=True,
                timeout=BROWSER_LIMIT_SECONDS,
                check=False,
            )
            log.extend((result.stdout, result.stderr))
            if result.returncode:
                return result.returncode
        return 0
    except subprocess.TimeoutExpired as expired:
        # The partial output names the cases that finished before the limit.
        partial = (expired.stdout or b"") + (expired.stderr or b"")
        log.append(partial.decode(errors="replace"))
        raise
    finally:
        # Playwright text diagnostics can include a visible one-time token.
        # Automatic screenshots, traces, and videos are disabled. Explicit workspace
        # images contain only synthetic observations and never credential screens.
        try:
            if log:
                report(stack, "".join(log), private_values)
            for diagnostic in output.rglob("*"):
                if diagnostic.is_file() and diagnostic.suffix in {".md", ".txt", ".json", ".log"}:
                    diagnostic.write_text(redact(diagnostic.read_text(), private_values))
        finally:
            stack.down(volumes=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path)
    parser.add_argument("--test-file", action="append", default=[])
    injection = parser.add_mutually_exclusive_group()
    injection.add_argument("--expire-session")
    injection.add_argument("--install-scale", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    try:
        if args.install_scale:
            if args.state is None:
                raise HarnessError("Scale injection requires an explicit fixture state")
            install_scale(args.state)
            return 0
        if args.expire_session:
            if args.state is None:
                raise HarnessError("Expiry injection requires an explicit fixture state")
            expire_session(args.state, args.expire_session)
            return 0
        exit_on_signals()
        return run(tuple(args.test_file))
    except HarnessError, OSError, ValueError, subprocess.TimeoutExpired:
        print(
            "Compiled-browser fixture check failed; inspect its private diagnostics",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
