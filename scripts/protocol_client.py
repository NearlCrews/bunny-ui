"""Run the isolated SDK client compatibility probe with the native package on its path."""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
environment = os.environ.copy()
environment["PYTHONPATH"] = str(ROOT / "experiments/protocol/src")
result = subprocess.run(
    [sys.executable, str(ROOT / "experiments/protocol/scripts/sdk_loopback.py")],
    cwd=ROOT,
    env=environment,
    check=False,
    timeout=60,
)
raise SystemExit(result.returncode)
