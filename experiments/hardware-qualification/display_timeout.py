"""Qualify the display timeout workflow on one physical Meshtastic radio over USB.

The run changes how long the display stays on, restores the original timeout, and compares the
radio's settings with a private baseline. The radio restarts after each change. See README.md in
this directory before you run it.
"""

import argparse
import asyncio
import os
import time
from functools import partial
from pathlib import Path
from typing import Any

from bunnyui.storage.database import Database
from bunnyui_meshtastic.generated.meshtastic import config_pb2
from bunnyui_meshtastic.local_display import LocalDisplayExchange
from usb_radio import (
    RESTART_SECONDS,
    SOURCE,
    Harness,
    Radio,
    Workflow,
    arguments,
    baseline,
    compare,
    direct,
    exchange,
    inspect,
    open_harness,
    post,
    receipt,
    retry,
    run,
)


def saved_seconds(radio: Radio) -> int:
    return config_pb2.Config.FromString(radio.settings["config.display"]).display.screen_on_secs


async def settled(harness: Harness, path: str, states: set[str]) -> dict[str, Any]:
    """Wait until the receipt leaves these states, within the request limit of the API."""
    deadline = time.monotonic() + 60
    while (receipt := harness.read(path))["state"] in states:
        assert time.monotonic() < deadline, f"The change is still {receipt['state']}"
        await asyncio.sleep(1)
    return receipt


async def change(workflow: Workflow, harness: Harness, before: int, after: int) -> dict[str, float]:
    """Apply one timeout, wait for the restart, and let the next connection confirm it."""
    base = workflow.base + "/settings/display"
    async with workflow.connected(harness, base) as task:
        read = await receipt(harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202))
        assert read["state"] == "verified", (read["state"], read["code"])
        assert read["reading"]["value"] == before, "The radio reports another timeout"
        edit = {
            "source_id": SOURCE,
            "revision": read["reading"]["revision"],
            "value": after,
        }
        preview = post(harness, base + "/previews", edit, 200)
        assert (preview["before"], preview["after"]) == (before, after)
        applying = time.monotonic()
        job = post(harness, base + "/changes", edit, 202)
        path = "/management/operations/" + job["id"]
        accepted = await settled(harness, path, {"queued", "reading", "writing"})
        assert accepted["state"] == "restarting", (accepted["state"], accepted["code"])
        await asyncio.wait({task}, timeout=RESTART_SECONDS)
        assert task.done(), "The radio did not restart"
        restarted = time.monotonic()
    await asyncio.sleep(2)
    async with workflow.connected(harness, base):
        saved = await settled(harness, path, {"restarting"})
        assert saved["state"] == "verified", (saved["state"], saved["code"])
        assert saved["reading"]["value"] == after
        return {
            "restarted_after_seconds": round(restarted - applying, 1),
            "confirm_seconds": round(time.monotonic() - applying, 1),
        }


async def put_back(port: str, original: Radio) -> bool:
    """Restore the timeout directly if the workflow could not. Return whether it had to."""
    seconds = saved_seconds(original)
    async with direct(port) as link:
        now = await inspect(link)
        if now.node != original.node:
            raise SystemExit("Another radio answered on this port. Nothing was written.")
        if saved_seconds(now) == seconds:
            return False
        key = os.urandom(32)
        read = await exchange(link, now, LocalDisplayExchange(original.node, revision_key=key))
        result = await exchange(
            link,
            now,
            LocalDisplayExchange(
                original.node,
                revision_key=key,
                expected_revision=read.revision,
                seconds=seconds,
            ),
        )
        if result.state != "restarting":
            raise SystemExit("RESTORE FAILED. Set the original timeout in the Meshtastic app.")
    # The comparison that follows has to read the radio after its restart.
    await asyncio.sleep(15)
    return True


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    before, report = await baseline(args)
    seconds = saved_seconds(before)
    report["saved_seconds"] = seconds
    if args.read_only:
        return {**report, "result": "read only"}
    if seconds == args.temporary_seconds:
        raise SystemExit("Choose another --temporary-seconds. Nothing was written.")
    try:
        workflow = Workflow(database, args.port, before, directory)
        with open_harness(
            database, owner_management_service=workflow.services.owner_management
        ) as harness:
            report["change"] = await change(workflow, harness, seconds, args.temporary_seconds)
            report["restore"] = await change(workflow, harness, args.temporary_seconds, seconds)
    finally:
        await asyncio.sleep(1)
        report["restored_directly"] = await retry(partial(put_back, args.port, before))
    await compare(args, before, report)
    return report


if __name__ == "__main__":
    options = arguments(__doc__)
    options.add_argument("--temporary-seconds", type=int, default=45)
    run(options, qualify)
