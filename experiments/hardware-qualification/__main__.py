"""Run one check: `python experiments/hardware-qualification owner_name --port …`."""

import runpy
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
# The checks use the application's packages and its test support from the working tree.
sys.path[:0] = [
    str(ROOT / path)
    for path in (
        ".",
        "backend/src",
        "plugins/meshtastic",
        "plugins/meshtastic_mqtt",
        "plugins/meshtastic_direct",
        "plugins/radio_io",
        "plugins/meshcore",
        "plugins/fixture",
        # The test support imports its neighbors by their short names.
        "backend/tests",
    )
]
CHECKS = sorted(
    path.stem for path in HERE.glob("*.py") if path.stem not in {"__main__", "usb_radio"}
)

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in CHECKS:
        raise SystemExit(f"Name one check: {', '.join(CHECKS)}")
    runpy.run_module(sys.argv.pop(1), run_name="__main__", alter_sys=True)
