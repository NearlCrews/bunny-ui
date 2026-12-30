"""Hash the public files behind a measurement, so that changing one invalidates it.

The selection is a conservative superset: whole public source roots, plus every local
source the Dockerfile copies. It never interprets `.dockerignore`, so it can cover files
that Docker leaves out. Private, generated, and linked files are never read.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Iterator
from pathlib import Path, PurePosixPath
from typing import TypedDict

DOCKERFILE = "deploy/Dockerfile"
SELECTION_POLICY = "conservative_superset"
SELECTION_DESCRIPTION = (
    "Every regular file under the public build, source, typing, compose, and harness roots, "
    "and under each local COPY or ADD source in the Dockerfile. The .dockerignore file is "
    "hashed but not applied, so files that Docker leaves out can be included. The listed "
    "exclusions and symbolic links are never read."
)
INPUT_ROOTS = (
    ".dockerignore",
    DOCKERFILE,
    "package.json",
    "package-lock.json",
    "pyproject.toml",
    "uv.lock",
    "backend/src",
    "backend/migrations",
    "plugins",
    "typings",
    "apps/web",
    "contracts/foundation-client",
    "tsconfig.json",
    "vite.config.ts",
    "svelte.config.js",
    "deploy/__init__.py",
    "deploy/fixture.py",
    "deploy/processes.py",
    "deploy/secret_files.py",
    "deploy/direct_fixture.py",
    "deploy/meshcore_fixture.py",
    "deploy/mqtt_fixture.py",
    "scripts/measure_direct_sources.py",
    "scripts/measure_meshcore_sources.py",
    "scripts/measurement_provenance.py",
)
EXCLUDED_DIRS = frozenset(
    {
        ".git",
        ".cache",
        ".venv",
        "node_modules",
        "dist",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "secrets",
        "captures",
        "backups",
    }
)
EXCLUDED_SUFFIXES = frozenset(
    {
        ".pyc",
        ".pyo",
        ".pyd",
        ".bin",
        ".dump",
        ".sqlite",
        ".sqlite3",
        ".sqlite3-journal",
        ".db",
        ".pem",
        ".key",
        ".p12",
        ".pfx",
        ".log",
    }
)
# Groups whose files are also listed one by one in the short summary.
SUMMARY_GROUPS = frozenset(
    {"build_definition", "dependency_locks", "compose_and_deploy", "harness_scripts"}
)
# Quotes, variables, wildcards, URLs, heredocs, JSON lists, and continuations all fail this.
PLAIN_PATH = re.compile(r"[A-Za-z0-9_./@+-]+")


class ProvenanceError(RuntimeError):
    """Inputs that cannot be identified safely, described by text that is safe to record."""


class GroupDigest(TypedDict):
    file_count: int
    sha256: str


class SelectionMethod(TypedDict):
    policy: str
    description: str
    excluded_directories: list[str]
    excluded_names: list[str]
    excluded_suffixes: list[str]


class ProvenanceManifest(TypedDict):
    method: SelectionMethod
    manifest_sha256: str
    file_count: int
    docker_copy_sources: list[str]
    groups: dict[str, GroupDigest]
    files: dict[str, str]


def is_excluded(relative: str) -> bool:
    """Report whether a repository-relative path is private, generated, or empty."""
    parts = PurePosixPath(relative).parts
    if not parts or any(part in EXCLUDED_DIRS for part in parts):
        return True
    name = parts[-1]
    if name == ".env" or name.startswith(".env."):
        return True
    return PurePosixPath(name).suffix.lower() in EXCLUDED_SUFFIXES


def docker_copy_sources(dockerfile: Path) -> tuple[str, ...]:
    """Read the local sources of plain, one-line COPY and ADD instructions.

    Copies from another stage or image are skipped. Any other form is rejected, because
    guessing at it could leave a build input out of the evidence.
    """
    if dockerfile.is_symlink() or not dockerfile.is_file():
        raise ProvenanceError("The measured Dockerfile must be a regular file")
    sources: set[str] = set()
    lines = dockerfile.read_text(encoding="utf-8").splitlines()
    for number, line in enumerate(lines, start=1):
        words = line.split()
        if not words or words[0].startswith("#"):
            continue
        # A build mount can read the context without a COPY instruction.
        if any(word.startswith("--mount") for word in words):
            raise ProvenanceError(f"Unsupported build mount on Dockerfile line {number}")
        if words[0].upper() not in {"COPY", "ADD"}:
            continue
        arguments = words[1:]
        if arguments and arguments[0].startswith("--from="):
            continue
        if len(arguments) < 2 or any(
            word.startswith("--") or not PLAIN_PATH.fullmatch(word) for word in arguments
        ):
            raise ProvenanceError(f"Unsupported copy syntax on Dockerfile line {number}")
        for word in arguments[:-1]:
            path = PurePosixPath(word)
            if path.is_absolute() or ".." in path.parts or is_excluded(path.as_posix()):
                raise ProvenanceError(f"Unsupported copy source on Dockerfile line {number}")
            sources.add(path.as_posix())
    return tuple(sorted(sources))


def _raise(error: OSError) -> None:
    raise error


def _input_files(root: Path, source: str) -> Iterator[str]:
    """Yield the permitted files at one named root, without following any link."""
    path = root
    for part in PurePosixPath(source).parts:
        path /= part
        if path.is_symlink():
            raise ProvenanceError("A measurement input root cannot be a symbolic link")
    if path.is_file():
        yield source
    elif path.is_dir():
        # An unreadable directory must stop the measurement, not shorten the manifest.
        for directory, names, filenames in path.walk(on_error=_raise):
            names[:] = [name for name in names if name not in EXCLUDED_DIRS]
            for filename in filenames:
                file = directory / filename
                relative = file.relative_to(root).as_posix()
                if not is_excluded(relative) and not file.is_symlink() and file.is_file():
                    yield relative


def _compose_files(root: Path) -> Iterator[str]:
    """Yield deployment YAML without reading other files beside it."""
    for path in (root / "deploy").iterdir():
        if path.suffix.lower() in {".yaml", ".yml"} and not path.is_symlink() and path.is_file():
            yield path.relative_to(root).as_posix()


def _group(relative: str) -> str:
    if relative in {DOCKERFILE, ".dockerignore"}:
        return "build_definition"
    if relative in {"pyproject.toml", "uv.lock", "package.json", "package-lock.json"}:
        return "dependency_locks"
    if relative in {
        "tsconfig.json",
        "vite.config.ts",
        "svelte.config.js",
    }:
        return "web_and_contracts"
    for prefix, name in (
        ("deploy/", "compose_and_deploy"),
        ("scripts/", "harness_scripts"),
        ("backend/src/", "backend_src"),
        ("backend/migrations/", "backend_migrations"),
        ("plugins/", "plugins"),
        ("typings/", "typings"),
        ("apps/web/", "web_and_contracts"),
        ("contracts/", "web_and_contracts"),
    ):
        if relative.startswith(prefix):
            return name
    return "extra_docker_copy"


def _sha256_file(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _tree_digest(entries: Iterable[tuple[str, str]]) -> str:
    digest = hashlib.sha256()
    for relative, file_sha in entries:
        digest.update(f"{relative}\0{file_sha}\n".encode())
    return digest.hexdigest()


def collect_manifest(root: Path) -> ProvenanceManifest:
    """Hash every selected input under one repository root, using relative paths only."""
    base = root.resolve()
    copy_sources = docker_copy_sources(base / DOCKERFILE)
    selected = set(_compose_files(base))
    for source in (*INPUT_ROOTS, *copy_sources):
        selected.update(_input_files(base, source))

    files = {relative: _sha256_file(base / relative) for relative in sorted(selected)}
    grouped: dict[str, list[tuple[str, str]]] = {}
    for relative, file_sha in files.items():
        grouped.setdefault(_group(relative), []).append((relative, file_sha))
    return {
        "method": {
            "policy": SELECTION_POLICY,
            "description": SELECTION_DESCRIPTION,
            "excluded_directories": sorted(EXCLUDED_DIRS),
            "excluded_names": [".env", ".env.*"],
            "excluded_suffixes": sorted(EXCLUDED_SUFFIXES),
        },
        "manifest_sha256": _tree_digest(files.items()),
        "file_count": len(files),
        "docker_copy_sources": list(copy_sources),
        "groups": {
            name: {"file_count": len(entries), "sha256": _tree_digest(entries)}
            for name, entries in sorted(grouped.items())
        },
        "files": files,
    }


def summary_hashes(manifest: ProvenanceManifest) -> dict[str, str]:
    """Return the manifest digest, key build and harness files, and group digests."""
    return {
        "manifest_sha256": manifest["manifest_sha256"],
        **{
            relative: file_sha
            for relative, file_sha in manifest["files"].items()
            if _group(relative) in SUMMARY_GROUPS
        },
        **{f"group:{name}": group["sha256"] for name, group in manifest["groups"].items()},
    }


def diff_file_maps(before: dict[str, str], after: dict[str, str]) -> set[str]:
    """Return every path that was added, removed, or changed."""
    return {path for path in before.keys() | after.keys() if before.get(path) != after.get(path)}
