"""Run complete foundation checks with fresh, explicitly owned local fixtures."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# The first stage takes about 55 minutes since M6, and each milestone adds cases to it.
STAGE_LIMIT_SECONDS = 5400
sys.path.insert(0, str(ROOT))

from deploy.fixture import HarnessError, initialize, local_environment, require_local_engine  # noqa: E402
from deploy.mqtt_fixture import owned_broker  # noqa: E402
from deploy.processes import exit_on_signals, run_stage  # noqa: E402

STAGES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("static checks, tests, contracts, and builds", ("npm", "run", "verify")),
    ("compatibility browser suite", ("npm", "run", "verify:browser")),
    ("compiled application browser suite", ("npm", "run", "verify:foundation:browser")),
    ("MQTT browser suite", ("npm", "run", "verify:mqtt:browser")),
    ("image build, backup, and restore", (sys.executable, "deploy/fixture.py", "test")),
    ("runtime npm audit", ("npm", "run", "audit:runtime")),
    ("Python dependency audit", ("npm", "run", "audit:python")),
    ("Go vulnerability audit", ("npm", "run", "audit:go")),
)


def main() -> int:
    require_local_engine()
    exit_on_signals()
    print("Foundation verification uses owned PostgreSQL and MQTT fixtures. Stages:")
    for label, _ in STAGES:
        print(f"  {label}")
    sys.stdout.flush()
    stack = initialize(test=True, app_port=None)
    try:
        stack.database_up()
        with owned_broker() as broker:
            environment = {
                **local_environment(),
                "BUNNY_UI_REQUIRE_INTEGRATION_FIXTURES": "1",
                "BUNNY_UI_TEST_DATABASE_CONFIG": str(stack.directory / "connection.json"),
                "BUNNY_UI_TEST_MQTT_CONFIG": str(broker.connection_file),
            }
            for index, (label, command) in enumerate(STAGES):
                print(f"\nFoundation stage {index + 1} of {len(STAGES)}: {label}", flush=True)
                status = run_stage(command, cwd=ROOT, env=environment, timeout=STAGE_LIMIT_SECONDS)
                if status:
                    print(
                        f"Foundation verification failed: {label}. "
                        f"Stages not run: {len(STAGES) - index - 1}.",
                        file=sys.stderr,
                    )
                    return status
    finally:
        stack.down(volumes=True)
    print("Complete foundation verification passed with isolated fixtures.")
    print("The pytest summaries above list any optional platform tests that were skipped.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except HarnessError, OSError, ValueError, subprocess.TimeoutExpired:
        print("Foundation verification failed; inspect local fixture diagnostics.", file=sys.stderr)
        raise SystemExit(1) from None
