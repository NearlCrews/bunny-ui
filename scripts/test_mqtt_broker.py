"""Run real MQTT acceptance against a uniquely owned local authenticated TLS broker."""

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from deploy.mqtt_fixture import owned_broker  # noqa: E402
from deploy.processes import exit_on_signals  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready-only", action="store_true")
    arguments = parser.parse_args()
    exit_on_signals()
    with owned_broker() as fixture:
        print(f"Owned MQTT fixture ready: {fixture.connection_file}", flush=True)
        if arguments.ready_only:
            return 0
        environment = {**os.environ, "BUNNY_UI_TEST_MQTT_CONFIG": str(fixture.connection_file)}
        result = subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "backend/tests/mqtt/test_broker.py",
                "-q",
                "-s",
            ],
            cwd=ROOT,
            env=environment,
            check=False,
        )
        return result.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("Owned MQTT fixture failed; inspect its private diagnostics.", file=sys.stderr)
        raise SystemExit(1) from None
