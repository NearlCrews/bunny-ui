"""Stop a check so that its own cleanup still removes the fixture that it created."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from contextlib import suppress
from pathlib import Path
from types import FrameType
from typing import NoReturn

# `Stack.down` stops containers for 15 seconds, and each of its commands has a limit.
CLEANUP_LIMIT_SECONDS = 240


def exit_on_signals() -> None:
    """Turn the first interrupt or termination into an exit, so that every `finally` runs.

    Python ends at SIGTERM without any cleanup. A runner such as uv can also forward an interrupt
    that this process already received, so later signals must not stop the cleanup.
    """

    def stop(signum: int, _frame: FrameType | None) -> NoReturn:
        for later in (signal.SIGINT, signal.SIGTERM):
            signal.signal(later, signal.SIG_IGN)
        print("Stopping. The cleanup of this check can take a few minutes.", file=sys.stderr)
        raise SystemExit(128 + signum)

    for signum in (signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, stop)


def run_stage(
    command: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    timeout: float,
    cleanup_timeout: float = CLEANUP_LIMIT_SECONDS,
) -> int:
    """Run a command in its own process group, and leave no process of it behind.

    An interrupt or the time limit reaches the group as SIGINT. The group then has a bounded time
    for its own cleanup before SIGKILL.
    """
    process = subprocess.Popen(command, cwd=cwd, env=env, start_new_session=True)
    try:
        return process.wait(timeout=timeout)
    except BaseException:
        _signal(process, signal.SIGINT)
        deadline = time.monotonic() + cleanup_timeout
        while _group_exists(process) and time.monotonic() < deadline:
            time.sleep(0.1)
        raise
    finally:
        _signal(process, signal.SIGKILL)
        process.wait()


def _group_exists(process: subprocess.Popen[bytes]) -> bool:
    process.poll()
    try:
        os.killpg(process.pid, 0)
    except ProcessLookupError:
        return False
    return True


def _signal(process: subprocess.Popen[bytes], signum: signal.Signals) -> None:
    with suppress(ProcessLookupError):
        os.killpg(process.pid, signum)
