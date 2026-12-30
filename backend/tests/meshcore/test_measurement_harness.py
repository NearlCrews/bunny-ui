"""Pure tests for MeshCore measurement provenance, output handling, and mutation checks."""

from __future__ import annotations

import hashlib
import json
import signal
from pathlib import Path
from typing import Any

import pytest

from deploy.fixture import HarnessError, Stack
from scripts import measure_meshcore_sources as harness
from scripts.measurement_provenance import (
    EXCLUDED_DIRS,
    EXCLUDED_SUFFIXES,
    ProvenanceError,
    collect_manifest,
)

TRACKED_REPORT_RELATIVE = "docs/implementation/2026-12-23-meshcore-source-resources.json"


def _write(root: Path, relative: str, content: str) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _fixture_entries() -> list[tuple[str, str]]:
    return [
        (
            "deploy/Dockerfile",
            "\n".join(
                [
                    "FROM node@sha256:aaaa AS web",
                    "COPY package.json package-lock.json ./",
                    "COPY apps/web ./apps/web",
                    "COPY contracts/foundation-client ./contracts/foundation-client",
                    "FROM python@sha256:bbbb AS deps",
                    "COPY --from=uv@sha256:cccc /uv /usr/local/bin/uv",
                    "COPY pyproject.toml uv.lock ./",
                    "FROM python@sha256:bbbb AS runtime",
                    "COPY --from=deps /app/.venv /app/.venv",
                    "COPY backend/src /app/backend/src",
                    "COPY backend/migrations /app/backend/migrations",
                    "COPY plugins/meshcore /app/plugins/meshcore",
                    "COPY --from=web /build/apps/web/dist /app/web",
                ]
            )
            + "\n",
        ),
        (
            ".dockerignore",
            "\n".join(
                [
                    "**",
                    "!package.json",
                    "!package-lock.json",
                    "!pyproject.toml",
                    "!uv.lock",
                    "!deploy/Dockerfile",
                    "!apps/web",
                    "!apps/web/**",
                    "!contracts/foundation-client",
                    "!contracts/foundation-client/**",
                    "!backend/src",
                    "!backend/src/**",
                    "!backend/migrations",
                    "!backend/migrations/**",
                    "!plugins/meshcore",
                    "!plugins/meshcore/**",
                    "**/.cache",
                    "**/.cache/**",
                    "**/node_modules",
                    "**/node_modules/**",
                    "**/dist",
                    "**/dist/**",
                    "**/__pycache__",
                    "**/__pycache__/**",
                    "**/*.pyc",
                    "**/.env",
                    "**/.env.*",
                    "**/secrets",
                    "**/secrets/**",
                    "**/backups",
                    "**/backups/**",
                    "**/captures",
                    "**/captures/**",
                    "**/*.bin",
                    "**/*.dump",
                    "**/*.sqlite",
                    "**/*.key",
                    "**/*.pem",
                ]
            )
            + "\n",
        ),
        ("pyproject.toml", '[project]\nname = "bunny-ui"\n'),
        ("uv.lock", "version = 1\n"),
        ("package.json", '{"name": "bunny-ui"}\n'),
        ("package-lock.json", '{"lockfileVersion": 3}\n'),
        ("deploy/compose.yaml", "services:\n  connectors:\n    mem_limit: 1g\n"),
        ("deploy/compose.test.yaml", "services:\n  app:\n    ports: []\n"),
        ("deploy/compose.serial.yaml", "services:\n  connectors:\n    devices: []\n"),
        ("deploy/compose.bluetooth.yaml", "services:\n  connectors:\n    volumes: []\n"),
        ("deploy/mqtt.fixture.yaml", "services:\n  broker:\n    image: mosquitto\n"),
        ("deploy/fixture.py", "# fixture\n"),
        ("deploy/processes.py", "# process cleanup\n"),
        ("deploy/secret_files.py", "# fixture provisioning\n"),
        ("deploy/direct_fixture.py", "# direct fixture\n"),
        ("deploy/meshcore_fixture.py", "# meshcore fixture\n"),
        ("deploy/mqtt_fixture.py", "# mqtt fixture\n"),
        ("scripts/measure_meshcore_sources.py", "# harness\n"),
        ("scripts/measure_direct_sources.py", "# direct harness\n"),
        ("scripts/measurement_provenance.py", "# provenance\n"),
        ("backend/src/bunnyui/app.py", "APP = True\n"),
        ("backend/src/bunnyui/data/schema.json", '{"version": 1}\n'),
        ("backend/migrations/env.py", "MIGRATE = True\n"),
        ("backend/migrations/versions/20261223_01_foundation.py", 'revision = "01"\n'),
        ("plugins/meshcore/bunnyui_meshcore/adapter.py", "ADAPTER = True\n"),
        ("typings/meshcore/__init__.pyi", "class MeshCore: ...\n"),
        ("apps/web/src/App.svelte", "<main>BunnyUI</main>\n"),
        ("apps/web/public/icon.svg", "<svg></svg>\n"),
        ("apps/web/vite.config.ts", "export default {};\n"),
        ("contracts/foundation-client/types.gen.ts", "export type Node = {};\n"),
        ("apps/web/index.html", "<!doctype html><html><body>BunnyUI</body></html>\n"),
        (
            TRACKED_REPORT_RELATIVE,
            json.dumps({"runs": [{"status": "passed", "baseline": True}]}, indent=2) + "\n",
        ),
    ]


def _build_fixture_tree(root: Path, *, reverse: bool = False) -> Path:
    entries = _fixture_entries()
    if reverse:
        entries = list(reversed(entries))
    for relative, content in entries:
        _write(root, relative, content)
    return root


def _fake_stack(root: Path) -> Stack:
    return Stack(
        directory=root / ".cache/bunny-ui/deploy/bunny-ui-m1-0123456789ab",
        project="bunny-ui-m1-0123456789ab",
        app_port=4180,
        test=True,
        uid=1000,
        gid=1000,
        fixture_mode=False,
    )


def test_provenance_manifest_is_deterministic_and_covers_build_inputs(tmp_path: Path) -> None:
    tree_a = _build_fixture_tree(tmp_path / "tree-a")
    tree_b = _build_fixture_tree(tmp_path / "tree-b", reverse=True)

    files_a, manifest_a = harness.collect_provenance(tree_a)
    files_repeat, manifest_repeat = harness.collect_provenance(tree_a)
    files_b, manifest_b = harness.collect_provenance(tree_b)

    assert files_a == files_repeat == files_b
    assert manifest_a == manifest_repeat == manifest_b
    assert manifest_a["file_count"] == len(files_a)
    assert TRACKED_REPORT_RELATIVE not in files_a
    assert set(manifest_a["groups"]) == {
        "backend_migrations",
        "backend_src",
        "build_definition",
        "compose_and_deploy",
        "dependency_locks",
        "harness_scripts",
        "plugins",
        "typings",
        "web_and_contracts",
    }
    expected = {
        relative: hashlib.sha256(content.encode()).hexdigest()
        for relative, content in _fixture_entries()
        if relative != TRACKED_REPORT_RELATIVE
    }
    assert manifest_a["files"] == files_a == expected
    assert list(manifest_a["files"]) == sorted(expected)
    assert sum(group["file_count"] for group in manifest_a["groups"].values()) == len(expected)
    assert str(tmp_path) not in json.dumps(manifest_a)


def test_manifest_records_its_conservative_selection_policy(tmp_path: Path) -> None:
    method = collect_manifest(_build_fixture_tree(tmp_path / "repo"))["method"]

    assert method["policy"] == "conservative_superset"
    assert ".dockerignore" in method["description"]
    assert method["excluded_directories"] == sorted(EXCLUDED_DIRS)
    assert method["excluded_suffixes"] == sorted(EXCLUDED_SUFFIXES)
    assert method["excluded_names"] == [".env", ".env.*"]


def test_summary_lists_only_key_files_and_group_digests(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    manifest = harness.provenance_manifest(tree)
    key_files = {
        "deploy/Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "package.json",
        "package-lock.json",
        "deploy/compose.yaml",
        "deploy/compose.test.yaml",
        "deploy/compose.serial.yaml",
        "deploy/compose.bluetooth.yaml",
        "deploy/mqtt.fixture.yaml",
        "deploy/processes.py",
        "deploy/secret_files.py",
        "deploy/fixture.py",
        "deploy/direct_fixture.py",
        "deploy/meshcore_fixture.py",
        "deploy/mqtt_fixture.py",
        "scripts/measure_meshcore_sources.py",
        "scripts/measure_direct_sources.py",
        "scripts/measurement_provenance.py",
    }

    expected = {
        "manifest_sha256": manifest["manifest_sha256"],
        **{relative: manifest["files"][relative] for relative in key_files},
        **{f"group:{name}": group["sha256"] for name, group in manifest["groups"].items()},
    }
    assert harness.file_hashes(tree) == expected
    report = harness.new_report(75, tree / "report.json", manifest)
    assert report["method"]["sha256"] == expected
    assert report["method"]["provenance"]["before"]["files"] == manifest["files"]


@pytest.mark.parametrize(
    "relative",
    [
        "deploy/Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "package.json",
        "package-lock.json",
        "backend/migrations/versions/20261223_01_foundation.py",
        "backend/src/bunnyui/data/schema.json",
        "plugins/meshcore/bunnyui_meshcore/adapter.py",
        "typings/meshcore/__init__.pyi",
        "apps/web/public/icon.svg",
        "apps/web/vite.config.ts",
        "contracts/foundation-client/types.gen.ts",
        "apps/web/index.html",
        "deploy/compose.yaml",
        "deploy/compose.test.yaml",
        "deploy/compose.serial.yaml",
        "deploy/mqtt.fixture.yaml",
        "deploy/processes.py",
        "deploy/secret_files.py",
        "scripts/measure_meshcore_sources.py",
        "scripts/measurement_provenance.py",
    ],
)
def test_modifying_relevant_input_changes_manifest(tmp_path: Path, relative: str) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    before = harness.provenance_manifest(tree)

    target = tree / relative
    target.write_text(target.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")

    after = harness.provenance_manifest(tree)
    assert after["manifest_sha256"] != before["manifest_sha256"]


def test_adding_migration_or_dockerfile_copy_source_changes_manifest(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    baseline = harness.provenance_manifest(tree)

    _write(tree, "backend/migrations/versions/20261224_02_meshcore.py", 'revision = "02"\n')
    with_migration = harness.provenance_manifest(tree)
    assert with_migration["manifest_sha256"] != baseline["manifest_sha256"]
    assert with_migration["file_count"] == baseline["file_count"] + 1

    _write(tree, "extra/settings.toml", "enabled = true\n")
    dockerfile = tree / "deploy/Dockerfile"
    dockerfile.write_text(
        dockerfile.read_text(encoding="utf-8") + "COPY extra/settings.toml /app/settings.toml\n",
        encoding="utf-8",
    )
    with_extra = harness.provenance_manifest(tree)
    assert "extra/settings.toml" in with_extra["docker_copy_sources"]
    assert "extra/settings.toml" in with_extra["files"]
    assert with_extra["groups"]["extra_docker_copy"]["file_count"] == 1

    _write(tree, "extra/settings.toml", "enabled = false\n")
    after_extra_edit = harness.provenance_manifest(tree)
    assert after_extra_edit["manifest_sha256"] != with_extra["manifest_sha256"]


def test_plain_copy_and_add_sources_are_discovered(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    _write(tree, "extra/one.toml", "one = 1\n")
    _write(tree, "extra/tree/nested/two.toml", "two = 2\n")
    _write(tree, "unrelated/notes.txt", "never selected\n")
    _write(
        tree,
        "deploy/Dockerfile",
        "FROM scratch AS build\n"
        "# COPY unrelated /app/unrelated\n"
        "ENV FIRST=1 \\\n"
        "    SECOND=2\n"
        "copy ./extra/one.toml extra/tree/ /app/\n"
        "ADD backend/src /app/backend/src\n"
        "COPY --from=build /unrelated /app/unrelated\n",
    )

    manifest = collect_manifest(tree)
    assert manifest["docker_copy_sources"] == ["backend/src", "extra/one.toml", "extra/tree"]
    assert "extra/one.toml" in manifest["files"]
    assert "extra/tree/nested/two.toml" in manifest["files"]
    assert not any(path.startswith("unrelated/") for path in manifest["files"])


@pytest.mark.parametrize(
    "instruction",
    [
        'COPY ["extra", "/app/extra"]',
        "COPY extra \\\n  /app/extra",
        "COPY $EXTRA /app/extra",
        "COPY extra/*.toml /app/extra/",
        'COPY "extra" /app/extra',
        "COPY --chown=1:1 extra /app/extra",
        "COPY <<EOF /app/extra\ntext\nEOF",
        "COPY extra",
        "ADD https://example.invalid/extra.tar /app/extra",
        "RUN --mount=type=bind,source=extra,target=/extra true",
        "RUN \\\n  --mount=target=/extra true",
        "COPY . /app",
        "COPY ../extra /app/extra",
        "COPY /extra /app/extra",
        "COPY secrets/token /app/token",
        "COPY apps/web/node_modules /app/node_modules",
        "COPY extra/.env /app/.env",
        "COPY extra/private.key /app/private.key",
    ],
)
def test_unsupported_dockerfile_inputs_fail_closed(tmp_path: Path, instruction: str) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    _write(tree, "deploy/Dockerfile", f"FROM scratch\n{instruction}\n")

    with pytest.raises(ProvenanceError, match=r"on Dockerfile line [23]$") as caught:
        collect_manifest(tree)
    assert str(tmp_path) not in str(caught.value)


def test_missing_dockerfile_and_linked_input_roots_fail_closed(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    outside = tmp_path / "outside"
    _write(outside, "nested/private.txt", "do-not-hash\n")
    (tree / "linked").symlink_to(outside, target_is_directory=True)
    dockerfile = _write(tree, "deploy/Dockerfile", "FROM scratch\nCOPY linked/nested /app/\n")

    with pytest.raises(ProvenanceError, match="symbolic link"):
        collect_manifest(tree)
    dockerfile.unlink()
    with pytest.raises(ProvenanceError, match="regular file"):
        collect_manifest(tree)


def test_dockerignore_is_hashed_but_never_narrows_the_selection(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    # The fixture allowlist names only plugins/meshcore, so Docker would skip this file.
    _write(tree, "plugins/unlisted/adapter.py", "ADAPTER = False\n")
    before, _ = harness.collect_provenance(tree)
    assert "plugins/unlisted/adapter.py" in before

    _write(tree, ".dockerignore", "**\n")
    after, _ = harness.collect_provenance(tree)
    assert harness.diff_file_maps(before, after) == {".dockerignore"}


def test_private_cache_secret_generated_and_symlink_files_are_excluded(tmp_path: Path) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    before_files, before_manifest = harness.collect_provenance(tree)

    for relative, content in [
        (".cache/bunny-ui/deploy/bunny-ui-m1-aaaaaaaaaaaa/state.json", '{"fixture": true}\n'),
        (".cache/bunny-ui/meshcore-source-resources.json", '{"runs": []}\n'),
        ("apps/web/node_modules/pkg/index.js", "module.exports = 1;\n"),
        ("apps/web/dist/index.html", "<html>built</html>\n"),
        ("apps/web/.env", "SECRET=1\n"),
        ("apps/web/.env.local", "TOKEN=2\n"),
        ("backend/src/bunnyui/__pycache__/app.cpython-314.pyc", "bytecode"),
        ("backend/src/secrets/private.key", "PRIVATE\n"),
        ("backend/src/bunnyui/cert.pem", "CERT\n"),
        ("plugins/meshcore/backups/backup.dump", "PGDMP\n"),
        ("plugins/meshcore/captures/capture.bin", "RAW\n"),
        ("plugins/meshcore/spool.sqlite", "SQLITE\n"),
        ("plugins/meshcore/observations.sqlite3-journal", "JOURNAL\n"),
        (".git/HEAD", "ref: refs/heads/main\n"),
        (".venv/bin/python", "binary\n"),
        (TRACKED_REPORT_RELATIVE, '{"runs": [{"updated": true}]}\n'),
    ]:
        _write(tree, relative, content)

    external = _write(tmp_path, "outside_secret.txt", "do-not-hash\n")
    (tree / "backend/src/bunnyui/symlinked.py").symlink_to(external)
    _write(tmp_path, "outside_tree/private.py", "PRIVATE = True\n")
    (tree / "plugins/meshcore/linked").symlink_to(
        tmp_path / "outside_tree", target_is_directory=True
    )

    after_files, after_manifest = harness.collect_provenance(tree)
    assert after_files == before_files
    assert after_manifest == before_manifest


def test_default_output_writes_under_cache_without_touching_tracked_docs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    tracked = tree / TRACKED_REPORT_RELATIVE
    tracked_before = tracked.read_bytes()
    monkeypatch.setattr(harness, "ROOT", tree)
    monkeypatch.setenv("BUNNY_UI_TEST_SECRET_CANARY", "secret-env-canary-value")

    cleanup_calls: list[str] = []

    def fake_run(
        _stack: Stack,
        _fixtures: dict[str, Any],
        _observe_seconds: int,
        report: dict[str, Any],
        **_kwargs: Any,
    ) -> None:
        # Simulate fixture state written under .cache during a live trial.
        _write(tree, ".cache/bunny-ui/deploy/bunny-ui-m1-0123456789ab/state.json", "{}\n")
        report["evidence_checks"] = {"sample_check": True}
        report["failed_checks"] = []

    def fake_cleanup(_stack: Stack, _fixtures: dict[str, Any]) -> dict[str, Any]:
        cleanup_calls.append("cleaned")
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    def fake_init(**_kwargs: object) -> Stack:
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "run", fake_run)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main([]) == 0
    assert harness.main([]) == 0
    assert cleanup_calls == ["cleaned", "cleaned"]
    assert tracked.read_bytes() == tracked_before

    default_path = tree / harness.DEFAULT_OUTPUT_RELATIVE
    assert default_path.is_file()
    raw_text = default_path.read_text(encoding="utf-8")
    assert str(tree) not in raw_text
    assert "secret-env-canary-value" not in raw_text
    assert ".cache/bunny-ui" not in raw_text

    saved = json.loads(raw_text)
    assert len(saved["runs"]) == 2
    latest = saved["runs"][-1]
    assert latest["status"] == "passed"
    assert latest["stage"] == "complete"
    assert latest["evidence_checks"]["inputs_unchanged"] is True
    assert latest["failed_checks"] == []
    assert latest["method"]["provenance"]["unchanged"] is True
    assert latest["method"]["provenance"]["changed_paths"] == []
    assert latest["method"]["provenance"]["before"] == latest["method"]["provenance"]["after"]
    assert "--output" not in latest["method"]["reproduce"]


def test_explicit_output_appends_history_and_rejects_arbitrary_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    tracked = tree / TRACKED_REPORT_RELATIVE
    monkeypatch.setattr(harness, "ROOT", tree)

    def fake_init(**_kwargs: object) -> Stack:
        return _fake_stack(tree)

    def fake_run(*_args: object, **_kwargs: object) -> None:
        return None

    def fake_cleanup(*_args: object) -> dict[str, Any]:
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "run", fake_run)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main(["--output", str(tracked)]) == 0
    saved = json.loads(tracked.read_text(encoding="utf-8"))
    assert len(saved["runs"]) == 2
    assert saved["runs"][0] == {"status": "passed", "baseline": True}
    assert saved["runs"][1]["status"] == "passed"
    assert saved["runs"][1]["method"]["reproduce"].endswith(f"--output {TRACKED_REPORT_RELATIVE}")

    external = tmp_path / "private-outside/report.json"
    assert harness.main(["--output", str(external)]) == 0
    external_text = external.read_text(encoding="utf-8")
    assert "private-outside" not in external_text
    assert str(tmp_path) not in external_text

    init_called = False

    def fail_if_called(**_kwargs: Any) -> Stack:
        nonlocal init_called
        init_called = True
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fail_if_called)

    for name, body in [
        ("not-json.json", "plain notes, do not overwrite\n"),
        ("list.json", "[1, 2, 3]\n"),
        ("wrong-key.json", '{"unrelated": true}\n'),
        ("extra-key.json", '{"runs": [], "keep_me": true}\n'),
        ("bad-entry.json", '{"runs": ["not-an-object"]}\n'),
    ]:
        bad = _write(tmp_path, name, body)
        with pytest.raises(HarnessError):
            harness.main(["--output", str(bad)])
        assert bad.read_text(encoding="utf-8") == body

    directory_output = tmp_path / "existing-dir"
    directory_output.mkdir()
    with pytest.raises(HarnessError):
        harness.main(["--output", str(directory_output)])

    symlink_output = tmp_path / "link.json"
    symlink_output.symlink_to(tracked)
    with pytest.raises(HarnessError):
        harness.main(["--output", str(symlink_output)])

    assert not init_called


def test_mutation_during_trial_fails_acceptance_and_runs_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    monkeypatch.setattr(harness, "ROOT", tree)
    cleaned: list[bool] = []

    def mutating_run(
        _stack: Stack,
        _fixtures: dict[str, Any],
        _observe_seconds: int,
        report: dict[str, Any],
        **_kwargs: Any,
    ) -> None:
        migration = tree / "backend/migrations/versions/20261223_01_foundation.py"
        migration.write_text('revision = "01-mutated"\n', encoding="utf-8")
        report["evidence_checks"] = {"sample_check": True}
        report["failed_checks"] = []

    def fake_cleanup(_stack: Stack, _fixtures: dict[str, Any]) -> dict[str, Any]:
        cleaned.append(True)
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    def fake_init(**_kwargs: object) -> Stack:
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "run", mutating_run)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main([]) == 1
    assert cleaned == [True]

    saved = json.loads((tree / harness.DEFAULT_OUTPUT_RELATIVE).read_text(encoding="utf-8"))
    run_entry = saved["runs"][-1]
    assert run_entry["status"] == "failed"
    assert run_entry["failure"] == "Measurement inputs changed during the trial"
    assert run_entry["evidence_checks"]["inputs_unchanged"] is False
    assert "inputs_unchanged" in run_entry["failed_checks"]
    provenance = run_entry["method"]["provenance"]
    assert provenance["unchanged"] is False
    assert provenance["changed_paths"] == ["backend/migrations/versions/20261223_01_foundation.py"]
    assert provenance["before"]["manifest_sha256"] != provenance["after"]["manifest_sha256"]


def test_mutation_during_image_build_is_detected_even_if_reverted_before_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    dockerfile = tree / "deploy/Dockerfile"
    original_dockerfile = dockerfile.read_text(encoding="utf-8")
    monkeypatch.setattr(harness, "ROOT", tree)
    database_started = False
    cleaned = False

    class MutatingStack:
        directory = tree / ".cache/bunny-ui/deploy/bunny-ui-m1-0123456789ab"
        project = "bunny-ui-m1-0123456789ab"

        def up(self, *, build: bool = True) -> None:
            assert build is True
            dockerfile.write_text(
                original_dockerfile + "# mutated during build\n",
                encoding="utf-8",
            )

        def database_up(self) -> None:
            nonlocal database_started
            database_started = True

    def fake_init(**_kwargs: object) -> MutatingStack:
        return MutatingStack()

    def fake_cleanup(_stack: Any, _fixtures: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleaned
        cleaned = True
        dockerfile.write_text(original_dockerfile, encoding="utf-8")
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main([]) == 1
    assert not database_started
    assert cleaned

    saved = json.loads((tree / harness.DEFAULT_OUTPUT_RELATIVE).read_text(encoding="utf-8"))
    run_entry = saved["runs"][-1]
    assert run_entry["status"] == "failed"
    assert run_entry["failure"] == "Measurement inputs changed during image build"
    provenance = run_entry["method"]["provenance"]
    assert provenance["unchanged"] is False
    assert provenance["changed_paths"] == ["deploy/Dockerfile"]
    assert provenance["after_build"]["manifest_sha256"] != provenance["before"]["manifest_sha256"]


def test_unsupported_dockerfile_stops_before_creating_resources(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    _write(tree, "deploy/Dockerfile", "FROM scratch\nCOPY . /app\n")
    monkeypatch.setattr(harness, "ROOT", tree)
    initialized = False

    def fake_init(**_kwargs: object) -> Stack:
        nonlocal initialized
        initialized = True
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fake_init)

    with pytest.raises(ProvenanceError):
        harness.main([])
    assert not initialized
    assert not (tree / harness.DEFAULT_OUTPUT_RELATIVE).exists()


def test_unsupported_dockerfile_change_during_trial_fails_and_runs_cleanup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    monkeypatch.setattr(harness, "ROOT", tree)
    cleaned: list[bool] = []

    def mutating_run(*_args: object, **_kwargs: object) -> None:
        _write(tree, "deploy/Dockerfile", "FROM scratch\nCOPY . /app\n")

    def fake_cleanup(*_args: object) -> dict[str, Any]:
        cleaned.append(True)
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    def fake_init(**_kwargs: object) -> Stack:
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "run", mutating_run)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main([]) == 1
    assert cleaned == [True]
    saved = json.loads((tree / harness.DEFAULT_OUTPUT_RELATIVE).read_text(encoding="utf-8"))
    run_entry = saved["runs"][-1]
    assert run_entry["status"] == "failed"
    assert run_entry["failure"] == "Unsupported copy source on Dockerfile line 2"
    assert run_entry["method"]["provenance"]["after"] is None


def test_interrupt_runs_cleanup_records_after_provenance_and_restores_signals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _build_fixture_tree(tmp_path / "repo")
    monkeypatch.setattr(harness, "ROOT", tree)
    original_sigint = signal.getsignal(signal.SIGINT)
    original_sigterm = signal.getsignal(signal.SIGTERM)
    cleaned = False

    def interrupted_run(*_args: Any, **_kwargs: Any) -> None:
        raise KeyboardInterrupt

    def fake_cleanup(_stack: Stack, _fixtures: dict[str, Any]) -> dict[str, Any]:
        nonlocal cleaned
        cleaned = True
        return {"complete": True, "failed_steps": [], "remaining_resources": {}}

    def fake_init(**_kwargs: object) -> Stack:
        return _fake_stack(tree)

    monkeypatch.setattr(harness, "initialize", fake_init)
    monkeypatch.setattr(harness, "run", interrupted_run)
    monkeypatch.setattr(harness, "clean_up", fake_cleanup)

    assert harness.main([]) == 1
    assert cleaned
    assert signal.getsignal(signal.SIGINT) == original_sigint
    assert signal.getsignal(signal.SIGTERM) == original_sigterm

    saved = json.loads((tree / harness.DEFAULT_OUTPUT_RELATIVE).read_text(encoding="utf-8"))
    run_entry = saved["runs"][-1]
    assert run_entry["status"] == "failed"
    assert run_entry["failure"] == "interrupted"
    assert run_entry["method"]["provenance"]["unchanged"] is True
    assert run_entry["method"]["provenance"]["after"] is not None


def test_real_repository_provenance_and_default_output() -> None:
    default_output = harness.resolve_output(None)
    assert default_output == harness.ROOT / ".cache/bunny-ui/meshcore-source-resources.json"
    assert "docs" not in default_output.relative_to(harness.ROOT).parts

    files, manifest = harness.collect_provenance(harness.ROOT)
    for required in (
        "deploy/Dockerfile",
        ".dockerignore",
        "pyproject.toml",
        "uv.lock",
        "package.json",
        "package-lock.json",
        "deploy/compose.yaml",
        "deploy/compose.test.yaml",
        "deploy/mqtt.fixture.yaml",
        "deploy/processes.py",
        "deploy/secret_files.py",
        "apps/web/index.html",
        "scripts/measure_meshcore_sources.py",
        "scripts/measurement_provenance.py",
        "backend/migrations/env.py",
        "typings/meshcore/__init__.pyi",
    ):
        assert required in files
    assert manifest["files"] == files
    assert "plugins/meshcore" in manifest["docker_copy_sources"]
    for source in manifest["docker_copy_sources"]:
        assert any(path == source or path.startswith(source + "/") for path in files)
    assert any(path.startswith("backend/src/") for path in files)
    assert any(path.startswith("plugins/meshcore/") for path in files)
    assert any(path.startswith("apps/web/") for path in files)
    assert any(path.startswith("contracts/foundation-client/") for path in files)
    assert not any(
        path.startswith((".cache/", ".git/", ".venv/", "docs/implementation/"))
        or "/node_modules/" in path
        or "/dist/" in path
        or "/__pycache__/" in path
        or "/secrets/" in path
        for path in files
    )
    assert str(harness.ROOT) not in json.dumps(manifest)
