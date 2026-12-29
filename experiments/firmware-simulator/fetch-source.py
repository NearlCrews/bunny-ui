"""Fetch the immutable upstream firmware into an isolated experiment cache."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

RECIPE = Path(__file__).resolve().parent
PINS = json.loads((RECIPE / "pins.json").read_text())
SOURCE = RECIPE.parents[1] / ".cache/bunny-ui/firmware-simulator/source"


def git(*arguments: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "core.hooksPath=/dev/null", *arguments],
        cwd=SOURCE,
        text=True,
        timeout=180,
    ).strip()


def main() -> None:
    SOURCE.mkdir(parents=True, exist_ok=False)
    git("init", "--quiet")
    git("remote", "add", "origin", PINS["firmware"]["repository"])
    git("fetch", "--depth=1", "origin", PINS["firmware"]["commit"])
    git("checkout", "--detach", "FETCH_HEAD")
    if git("rev-parse", "HEAD") != PINS["firmware"]["commit"]:
        raise ValueError("Fetched source does not match the immutable firmware pin")
    git("submodule", "update", "--init", "--recursive", "--depth=1")
    print(f"Pinned source: {SOURCE}")
    print(git("submodule", "status", "--recursive"))


if __name__ == "__main__":
    main()
