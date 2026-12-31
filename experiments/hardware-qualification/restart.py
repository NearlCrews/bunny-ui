"""Qualify the restart workflow on one physical Meshtastic radio over USB.

The run restarts the radio once, confirms the new start on the next connection, and compares the
radio's settings with a private baseline. See README.md in this directory before you run it.
"""

import argparse
from pathlib import Path

from bunnyui.storage.database import Database
from usb_radio import Workflow, arguments, baseline, change, compare, open_harness, run


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    before, report = await baseline(args)
    if args.read_only:
        return {**report, "result": "read only"}
    workflow = Workflow(database, args.port, before, directory)
    with open_harness(
        database, owner_management_service=workflow.services.owner_management
    ) as harness:
        report["restart"] = await change(workflow, harness, "restart", None, None)
    # A restart saves nothing, so there is nothing to restore.
    report["restored_directly"] = False
    await compare(args, before, report)
    return report


if __name__ == "__main__":
    run(arguments(__doc__), qualify)
