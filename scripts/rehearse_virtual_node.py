"""Run a virtual node against a fake radio, so that a person can try an app without a mesh."""

import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    paths = project["tool"]["pytest"]["ini_options"]["pythonpath"]
    environment = os.environ | {"PYTHONPATH": os.pathsep.join(str(ROOT / item) for item in paths)}
    module = "backend.tests.virtual_node.rehearsal"
    os.chdir(ROOT)
    os.execve(sys.executable, [sys.executable, "-m", module, *sys.argv[1:]], environment)


if __name__ == "__main__":
    main()
