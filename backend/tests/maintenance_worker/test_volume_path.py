"""The worker uses a read-only capacity mount and can report its progress."""

import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from bunnyui.runtime import cli
from bunnyui.runtime.config import Config, ConfigError
from sqlalchemy.engine import URL

VARIABLE = "BUNNY_UI_DATABASE_VOLUME_PATH"


@pytest.fixture
def values(tmp_path: Path) -> dict[str, str]:
    password = tmp_path / "database-password"
    password.write_text("fixture-db")
    password.chmod(0o600)
    return {"BUNNY_UI_DATABASE_PASSWORD_FILE": str(password)}


def test_volume_path_is_optional_and_does_not_have_to_exist(values: dict[str, str]) -> None:
    assert Config(URL.create("postgresql+psycopg"), "fixture").database_volume_path is None
    assert Config.from_env(values).database_volume_path is None
    assert Config.from_env({**values, VARIABLE: ""}).database_volume_path is None
    # A missing mount becomes an unknown measurement. It must not stop the worker.
    configured = Config.from_env({**values, VARIABLE: "/fictional/absent"})
    assert configured.database_volume_path == Path("/fictional/absent")


@pytest.mark.parametrize(
    "value", ["database-space", "./space", "~/space", "/space/../etc", "/space\n", " /space"]
)
def test_volume_path_must_be_absolute_and_plain(values: dict[str, str], value: str) -> None:
    with pytest.raises(ConfigError, match=r"^database volume path must be ") as failed:
        Config.from_env({**values, VARIABLE: value})
    assert value not in str(failed.value)


class ReadyDatabase:
    def __init__(self, _url: object) -> None:
        pass

    def schema_ready(self) -> bool:
        return True

    def dispose(self) -> None:
        pass


@pytest.mark.parametrize(
    ("path", "progress"), [(None, None), (Path("/database-space"), Path("/health/worker"))]
)
def test_worker_role_receives_the_configured_paths(
    monkeypatch: pytest.MonkeyPatch, path: Path | None, progress: Path | None
) -> None:
    calls: list[dict[str, Any]] = []

    def services(_config: object, _database: object) -> SimpleNamespace:
        return SimpleNamespace()

    def worker(_database: object, _stop: object, **options: Any) -> None:
        calls.append(options)

    monkeypatch.setattr(cli, "Database", ReadyDatabase)
    monkeypatch.setattr(cli, "compose", services)
    monkeypatch.setattr(cli, "run_worker", worker)
    if progress is None:
        monkeypatch.delenv("BUNNY_UI_WORKER_PROGRESS_PATH", raising=False)
    else:
        monkeypatch.setenv("BUNNY_UI_WORKER_PROGRESS_PATH", str(progress))
    config = Config(URL.create("postgresql+psycopg"), "fixture", database_volume_path=path)
    assert cli.run_role("worker", config) == 0
    assert calls == [{"free_space_path": path, "progress_path": progress}]


def test_compose_mounts_only_a_read_only_capacity_subdirectory_in_the_worker() -> None:
    document = (Path(__file__).resolve().parents[3] / "deploy/compose.yaml").read_text()
    shared, remainder = document.split("\nservices:\n", 1)
    services = remainder.split("\nnetworks:\n", 1)[0]
    blocks = {
        block.split(":", 1)[0]: block
        for block in re.split(r"(?m)^  (?=[a-z]+:$)", services)
        if block
    }
    assert VARIABLE not in shared
    for text in (VARIABLE, "/database-space"):
        assert [name for name, block in blocks.items() if text in block] == ["worker"]
    # Only PostgreSQL itself can write to its volume.
    volume = re.compile(r"- database:/|source: database")
    assert {name for name, block in blocks.items() if volume.search(block)} == {
        "database",
        "worker",
    }
    worker = blocks["worker"]
    assert f"{VARIABLE}: /database-space" in worker
    mount = re.search(r"(?m)^      - type: volume\n(?:        .+\n)+", worker)
    assert mount is not None and worker.count("- type:") == 1
    assert "target: /database-space" in mount[0] and "read_only: true" in mount[0]
    assert "subpath: .bunnyui-space" in mount[0]
    # The worker has only the password of its own database account.
    assert re.findall(r"(?m)^    secrets: (.+)$", worker) == ["[database_worker_password]"]
    # It keeps the shared network and user.
    for added in ("networks", "ports", "user", "cap_add", "privileged", "devices"):
        assert f"    {added}:" not in worker
