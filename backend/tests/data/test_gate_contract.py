"""Behavioral checks for required integration coverage and the complete foundation gate."""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from xml.etree import ElementTree

import pytest

from scripts import verify_foundation as gate

ROOT = Path(__file__).resolve().parents[3]

MIXED_SUITE = """
import pytest


@pytest.mark.integration
def test_database_fixture(database):
    raise AssertionError("this body requires an owned database")


@pytest.mark.integration
def test_skip_in_body():
    pytest.skip("owned fixture was not provided")


@pytest.mark.skipif(True, reason="optional host executable is absent")
def test_optional_platform():
    raise AssertionError("this body requires the optional executable")


def test_unit():
    pass
"""


# The copied conftest needs what every test of this repository can import.
PYTHONPATH: list[str] = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"][
    "ini_options"
]["pythonpath"]


def run_suite(directory: Path, sources: dict[str, str], *, required: bool) -> tuple[int, Path]:
    """Run synthetic tests in a separate process with the real integration policy."""
    (directory / "conftest.py").write_text((ROOT / "backend/tests/conftest.py").read_text())
    (directory / "pytest.ini").write_text(
        "[pytest]\n"
        f"pythonpath = {' '.join(str(ROOT / path) for path in PYTHONPATH)}\n"
        "markers =\n    integration: requires an owned fixture\n"
    )
    for name, source in sources.items():
        (directory / name).write_text(source)
    environment = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    if required:
        environment["BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES"] = "1"
    report = directory / "report.xml"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--import-mode=importlib",
            "-p",
            "no:cacheprovider",
            f"--junitxml={report}",
        ],
        cwd=directory,
        env=environment,
        capture_output=True,
        timeout=60,
        check=False,
    )
    return result.returncode, report


@pytest.mark.parametrize(
    ("required", "status", "integration_outcomes"),
    [(False, 0, ("skipped", "skipped")), (True, 1, ("error", "failure"))],
)
def test_only_required_integration_skips_become_failures(
    tmp_path: Path, required: bool, status: int, integration_outcomes: tuple[str, str]
) -> None:
    returncode, report = run_suite(tmp_path, {"test_mixed.py": MIXED_SUITE}, required=required)
    outcomes = {
        case.attrib["name"]: next((child.tag for child in case), "passed")
        for case in ElementTree.parse(report).iter("testcase")
    }
    assert returncode == status
    assert outcomes == {
        "test_database_fixture": integration_outcomes[0],
        "test_skip_in_body": integration_outcomes[1],
        "test_optional_platform": "skipped",
        "test_unit": "passed",
    }


@pytest.mark.parametrize(
    ("marker", "succeeds"), [("pytestmark = pytest.mark.integration", False), ("", True)]
)
def test_required_integration_module_cannot_disappear_during_collection(
    tmp_path: Path, marker: str, succeeds: bool
) -> None:
    skipped_module = (
        f'import pytest\n\npytest.importorskip("absent_fictional_module")\n{marker}\n\n\n'
        "def test_never_collected():\n    pass\n"
    )
    returncode, _ = run_suite(
        tmp_path,
        {"test_module.py": skipped_module, "test_unit.py": "def test_unit():\n    pass\n"},
        required=True,
    )
    assert (returncode == 0) is succeeds


class GateHarness:
    """Record gate stages and fixture lifetime without starting processes or containers."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.events: list[str] = []
        self.environments: list[dict[str, str]] = []
        self.failing_stage: str | None = None

    def initialize(self, *, test: bool, app_port: int | None) -> GateHarness:
        assert test and app_port is None
        return self

    def database_up(self) -> None:
        self.events.append("database-up")

    def down(self, *, volumes: bool) -> None:
        assert volumes
        self.events.append("database-down")

    @contextmanager
    def owned_broker(self) -> Generator[SimpleNamespace]:
        self.events.append("broker-up")
        try:
            yield SimpleNamespace(connection_file=self.directory / "broker.json")
        finally:
            self.events.append("broker-down")

    def run_stage(self, command: tuple[str, ...], **options: Any) -> int:
        self.events.append(command[-1])
        self.environments.append(options["env"])
        return 9 if command[-1] == self.failing_stage else 0


def refuse_process(*_command: Any, **_options: Any) -> None:
    raise AssertionError("The gate must not start a process in this test")


@pytest.fixture
def harness(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> GateHarness:
    value = GateHarness(tmp_path)
    monkeypatch.setattr(gate, "require_local_engine", lambda: None)
    monkeypatch.setattr(gate, "initialize", value.initialize)
    monkeypatch.setattr(gate, "owned_broker", value.owned_broker)
    monkeypatch.setattr(gate, "exit_on_signals", lambda: None)
    monkeypatch.setattr(gate, "run_stage", value.run_stage)
    # A stage that really starts would run this test again, without an end.
    monkeypatch.setattr(subprocess, "Popen", refuse_process)
    return value


def test_complete_gate_requires_both_owned_fixtures_for_every_stage(
    harness: GateHarness, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BUNNY_UI_TEST_DATABASE_CONFIG", "/fictional/unowned.json")
    monkeypatch.setenv("BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES", "0")
    assert gate.main() == 0
    assert harness.events[:2] == ["database-up", "broker-up"]
    assert harness.events[-2:] == ["broker-down", "database-down"]
    assert len(harness.environments) == len(gate.STAGES)
    for environment in harness.environments:
        assert environment["BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES"] == "1"
        assert environment["BUNNY_UI_TEST_DATABASE_CONFIG"] == str(
            harness.directory / "connection.json"
        )
        assert environment["BUNNY_UI_TEST_MQTT_CONFIG"] == str(harness.directory / "broker.json")
    assert "Complete foundation verification passed" in capsys.readouterr().out


@pytest.mark.parametrize("stage", ["verify", "audit:runtime", "audit:python"])
def test_failed_stage_or_audit_blocks_acceptance_and_cleans_up(
    harness: GateHarness, capsys: pytest.CaptureFixture[str], stage: str
) -> None:
    harness.failing_stage = stage
    assert gate.main() == 9
    assert harness.events[-3:] == [stage, "broker-down", "database-down"]
    assert "Complete foundation verification passed" not in capsys.readouterr().out
