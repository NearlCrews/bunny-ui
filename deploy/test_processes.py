"""An interrupted check still removes what it created."""

import os
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path

from deploy.fixture import ROOT, local_environment
from deploy.processes import run_stage

# It stands for a driver that creates a fixture. Its cleanup takes longer than the
# 0.25 seconds that `subprocess.run` gives a child after an interrupt.
DRIVER = """
import subprocess, sys, time
from pathlib import Path
from deploy.processes import exit_on_signals
exit_on_signals()
marks = Path(sys.argv[1])
try:
    child = subprocess.Popen(["sleep", "60"])
    (marks / "started").write_text(str(child.pid))
    subprocess.run(["sleep", "60"], check=False)
finally:
    time.sleep(1)
    (marks / "cleaned").touch()
"""

# It stands for the complete verification, which runs the driver behind another process.
VERIFIER = """
import os, sys
from pathlib import Path
from deploy.processes import exit_on_signals, run_stage
exit_on_signals()
run_stage(
    ("sh", "-c", '"$0" -c "$1" "$2"; exit 1', sys.executable, sys.argv[2], sys.argv[1]),
    cwd=Path.cwd(), env=os.environ, timeout=60,
)
"""


def running(pid: int) -> bool:
    stat = Path(f"/proc/{pid}/stat")
    return stat.exists() and stat.read_text().rpartition(")")[2].split()[0] != "Z"


class InterruptedCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.marks = Path(directory.name)

    def started(self) -> int:
        """Wait for the driver, and return its long child process."""
        mark = self.marks / "started"
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if mark.exists() and mark.read_text():
                return int(mark.read_text())
            time.sleep(0.02)
        self.fail("the driver did not start")

    def start(self, program: str, *arguments: str) -> subprocess.Popen[str]:
        process = subprocess.Popen(
            [sys.executable, "-c", textwrap.dedent(program), str(self.marks), *arguments],
            cwd=ROOT,
            env=local_environment(),
            stderr=subprocess.PIPE,
            text=True,
        )
        self.addCleanup(process.kill)
        return process

    def test_a_signal_lets_a_driver_clean_up_and_a_second_one_does_not_stop_that(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                process = self.start(DRIVER)
                os.kill(self.started(), signal.SIGKILL)
                process.send_signal(signum)
                time.sleep(0.4)
                process.send_signal(signal.SIGINT)
                _, errors = process.communicate(timeout=10)
                self.assertEqual(process.returncode, 128 + signum)
                self.assertIn("cleanup", errors)
                (self.marks / "cleaned").unlink()
                (self.marks / "started").unlink()

    def test_an_interrupted_verification_waits_for_the_cleanup_of_its_stage(self) -> None:
        for signum in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(signal=signum.name):
                process = self.start(VERIFIER, DRIVER)
                child = self.started()
                process.send_signal(signum)
                process.communicate(timeout=10)
                self.assertEqual(process.returncode, 128 + signum)
                (self.marks / "cleaned").unlink()
                (self.marks / "started").unlink()
                self.assertFalse(running(child))

    def test_a_stage_at_its_limit_cleans_up_and_leaves_no_process(self) -> None:
        command = [sys.executable, "-c", DRIVER, str(self.marks)]
        with self.assertRaises(subprocess.TimeoutExpired):
            run_stage(command, cwd=ROOT, env=local_environment(), timeout=1.5)
        self.assertTrue((self.marks / "cleaned").exists())
        self.assertFalse(running(self.started()))

    def test_a_stage_that_never_ends_is_killed(self) -> None:
        stubborn = "import signal, time; signal.signal(2, signal.SIG_IGN); time.sleep(60)"
        began = time.monotonic()
        with self.assertRaises(subprocess.TimeoutExpired):
            run_stage(
                [sys.executable, "-c", stubborn],
                cwd=ROOT,
                env=local_environment(),
                timeout=1,
                cleanup_timeout=0.5,
            )
        self.assertLess(time.monotonic() - began, 10)

    def test_a_stage_returns_the_status_of_its_command(self) -> None:
        status = run_stage(["sh", "-c", "exit 7"], cwd=ROOT, env=local_environment(), timeout=10)
        self.assertEqual(status, 7)
