"""Qualify the display timeout workflow on one physical Meshtastic radio over USB.

The run changes how long the display stays on, restores the original timeout, and compares the
radio's settings with a private baseline. The radio restarts after each change. See README.md in
this directory before you run it.
"""

import argparse
from pathlib import Path

from bunnyui.storage.database import Database
from usb_radio import Radio, arguments, change_and_restore, run


def saved_seconds(radio: Radio) -> int:
    return radio.section["display"].display.screen_on_secs


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    return await change_and_restore(
        args,
        database,
        directory,
        "display",
        "display",
        saved_seconds,
        args.temporary_seconds,
    )


if __name__ == "__main__":
    options = arguments(__doc__)
    options.add_argument("--temporary-seconds", type=int, default=45)
    run(options, qualify)
