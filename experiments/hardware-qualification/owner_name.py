"""Qualify the local name workflow on one physical Meshtastic radio over USB.

The run renames the radio, restores its name, and compares its settings with a private baseline.
See README.md in this directory before you run it.
"""

import argparse
import asyncio
import os
import time
from functools import partial
from pathlib import Path

from bunnyui.storage.database import Database
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from usb_radio import (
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


async def rename(workflow: Workflow, harness: Harness, before: str, after: str) -> dict[str, float]:
    """Read, preview, apply, and confirm one name on a new connection."""
    base = workflow.base
    started = time.monotonic()
    async with workflow.connected(harness, base) as task:
        connected = time.monotonic()
        read = await receipt(harness, post(harness, base + "/reads", {"source_id": SOURCE}, 202))
        assert read["state"] == "verified", (read["state"], read["code"])
        assert read["snapshot"]["long_name"] == before, "The radio reports another name"
        assert read["snapshot"]["rename_blocked_reason"] is None, "This owner is read-only"
        edit = {
            "source_id": SOURCE,
            "revision": read["snapshot"]["revision"],
            "long_name": after,
        }
        preview = post(harness, base + "/previews", edit, 200)
        assert (preview["before"], preview["after"]) == (before, after)
        applying = time.monotonic()
        saved = await receipt(harness, post(harness, base + "/changes", edit, 202))
        assert saved["state"] == "verified", (saved["state"], saved["code"])
        assert saved["snapshot"]["long_name"] == after
        confirmed = time.monotonic()
        # Leave the radio alone until its restart ends this connection.
        await asyncio.wait({task}, timeout=20)
        return {
            "connect_seconds": round(connected - started, 1),
            "confirm_seconds": round(confirmed - applying, 1),
            "restarted_after_seconds": round(time.monotonic() - confirmed, 1)
            if task.done()
            else -1,
        }


async def put_back(port: str, original: Radio) -> bool:
    """Restore the saved name directly if the workflow could not. Return whether it had to."""
    async with direct(port) as link:
        now = await inspect(link)
        if now.node != original.node:
            raise SystemExit("Another radio answered on this port. Nothing was written.")
        if now.owner.long_name == original.owner.long_name:
            return False
        key = os.urandom(32)

        def op(action: str, revision: str | None = None) -> LocalOwnerExchange:
            return LocalOwnerExchange(
                original.node,
                "rename" if action == "rename" else "read",
                revision_key=key,
                local_public_key=original.public_key or None,
                expected_revision=revision,
                long_name=original.owner.long_name if action == "rename" else None,
            )

        read = await exchange(link, now, op("read"))
        result = await exchange(link, now, op("rename", read.revision))
        if result.state != "verified":
            raise SystemExit("RESTORE FAILED. Set the original name in the Meshtastic app.")
    return True


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    before, report = await baseline(args)
    if args.read_only or not report["canonical_owner_id"]:
        return {**report, "result": "read only"}
    name = before.owner.long_name
    try:
        workflow = Workflow(database, args.port, before, directory)
        with open_harness(
            database, owner_management_service=workflow.services.owner_management
        ) as harness:
            report["rename"] = await rename(workflow, harness, name, args.temporary_name)
            report["restore"] = await rename(workflow, harness, args.temporary_name, name)
    finally:
        await asyncio.sleep(1)
        report["restored_directly"] = await retry(partial(put_back, args.port, before))
    await compare(args, before, report)
    return report


if __name__ == "__main__":
    options = arguments(__doc__)
    options.add_argument("--temporary-name", default="BunnyUI name test")
    run(options, qualify)
