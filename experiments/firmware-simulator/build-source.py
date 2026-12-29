"""Build the optional pinned source route without installing tools on the host."""

from __future__ import annotations

import subprocess
from pathlib import Path

RECIPE = Path(__file__).resolve().parent
CACHE = RECIPE.parents[1] / ".cache/bunny-ui/firmware-simulator"


def main() -> None:
    if not (CACHE / "source/.git").is_dir():
        raise SystemExit("Run fetch-source.py first")
    output = CACHE / "source-build"
    output.mkdir(exist_ok=False)
    subprocess.run(
        [
            "docker",
            "buildx",
            "build",
            "--platform",
            "linux/amd64",
            "--file",
            str(RECIPE / "Dockerfile.source"),
            "--output",
            f"type=local,dest={output}",
            str(CACHE / "source"),
        ],
        check=True,
        timeout=1800,
    )
    print(f"Native binary and dependency inventory: {output}")


if __name__ == "__main__":
    main()
