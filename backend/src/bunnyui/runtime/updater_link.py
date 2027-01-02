"""The app's side of the update button.

systemd on the host listens on a private socket in this directory, which is mounted read-only.
A connection can only start the command that a person would run in a terminal. The directory
also holds the result of the last update that the button started.
"""

import socket
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from bunnyui.domain.observations import utc_now
from bunnyui.domain.updates import UpdateError, UpdateRun
from bunnyui.runtime.config import shown_line

MAX_STATUS_BYTES = 8192
MAX_TEXT = 2000
# RuntimeMaxSec in the units of deploy/update-button.sh is the same.
LONGEST_RUN = timedelta(hours=6)
STOPPED = "The update stopped before its end."
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
_SECONDS = 5.0
# What the helper can answer besides "started".
_REFUSALS = {"busy": "update_running", "wait": "update_wait"}


class HostUpdater:
    def __init__(
        self,
        directory: Path,
        clock: Callable[[], datetime] = utc_now,
        boot_id: Path = BOOT_ID,
    ) -> None:
        self._directory, self._clock, self._boot_id = directory, clock, boot_id

    def run(self) -> UpdateRun | None:
        """Read the update that runs now, or the last one if it failed."""
        try:
            with (self._directory / "status").open("rb") as file:
                raw = file.read(MAX_STATUS_BYTES + 1)
            lines = raw.decode(errors="replace").splitlines()
            values = dict(line.split("=", 1) for line in lines)
            started = datetime.fromtimestamp(int(values["started"]), UTC)
            # After a power failure, this is later than the start.
            written = datetime.fromtimestamp(int(values["written"]), UTC)
            state, boot = values["state"], values["boot"]
        except OSError, ValueError, KeyError, OverflowError:
            return None
        if len(raw) > MAX_STATUS_BYTES or state not in ("running", "failed"):
            return None
        reason, back = (shown_line(values.get(name), MAX_TEXT) for name in ("reason", "back"))
        if state == "running":
            if boot == self._this_boot() and abs(self._clock() - written) < LONGEST_RUN:
                return UpdateRun("running", started, None, None, False)
            # Nothing was left to write the end, such as after a power failure.
            reason, back = STOPPED, None
        return UpdateRun("failed", started, reason, back, values.get("returned") == "true")

    def _this_boot(self) -> str | None:
        try:
            return self._boot_id.read_text().strip()
        except OSError:
            return None

    def start(self) -> None:
        """Start the update, or raise why not. Nothing starts unless the helper is there now."""
        try:
            with socket.socket(socket.AF_UNIX) as connection:
                connection.settimeout(_SECONDS)
                connection.connect(str(self._directory / "socket"))
                # The helper waits only briefly, so a request cannot start something later.
                with connection.makefile("rb") as answers:
                    if answers.readline(16) != b"ready\n":
                        raise UpdateError("update_button_silent", 503)
                    connection.sendall(b"update\n")
                    answer = answers.readline(16).decode().strip()
        except OSError, UnicodeDecodeError:
            raise UpdateError("update_button_silent", 503) from None
        if answer != "started":
            raise UpdateError(_REFUSALS.get(answer, "update_button_silent"), 409)
