"""Qualify a name change over the mesh between two physical Meshtastic radios.

The connected radio changes the name of the target and restores it. Both radios are on USB, so
the run can compare them with private baselines and always put them back. If they use different
presets or frequency slots, the target joins the connected radio's mesh for the length of the
run. See README.md in this directory before you run it.
"""

import argparse
import asyncio
import time
from functools import partial
from pathlib import Path
from typing import Any

from bunnyui.storage.database import Database
from bunnyui_meshtastic.generated.meshtastic import config_pb2, module_config_pb2
from owner_name import put_back
from usb_radio import (
    RESTART_DELAY,
    SOURCE,
    Harness,
    Radio,
    Workflow,
    arguments,
    baseline,
    compare,
    direct,
    inspect,
    open_harness,
    post,
    retry,
    run,
    settled,
    write_section,
)

# A request can take 150 seconds before BunnyUI gives up.
WAITING = {"queued", "reading", "writing", "checking"}
REQUEST_SECONDS = 180


def joined(target: Radio, sender: Radio) -> config_pb2.Config:
    """The target's radio section with the preset and the frequency slot of the sender."""
    theirs, ours = sender.section["lora"].lora, target.section["lora"]
    if not (theirs.use_preset and theirs.channel_num and theirs.region == ours.lora.region):
        raise SystemExit("The sender needs a preset, a fixed slot, and the target's region.")
    if theirs.override_frequency or ours.lora.override_frequency:
        raise SystemExit("A radio with its own frequency ignores the slot. Nothing was written.")
    ours.lora.use_preset = True
    ours.lora.modem_preset, ours.lora.channel_num = theirs.modem_preset, theirs.channel_num
    return ours


def uses_mqtt(radio: Radio) -> bool:
    saved = radio.settings.get("moduleConfig.mqtt", b"")
    return module_config_pb2.ModuleConfig.FromString(saved).mqtt.enabled


async def request(harness: Harness, base: str, action: str, body: dict[str, Any]) -> dict[str, Any]:
    job = post(harness, f"{base}/{action}", {"source_id": SOURCE, **body}, 202)
    return await settled(
        harness, "/management/operations/" + job["id"], WAITING, seconds=REQUEST_SECONDS
    )


async def rename(harness: Harness, base: str, before: str, after: str) -> dict[str, object]:
    started = time.monotonic()
    reads = 1
    # A lost read is harmless, so it may repeat. A change is sent once.
    while (read := await request(harness, base, "reads", {}))["code"] == "owner_remote_silent":
        assert reads < 3, "The target does not answer"
        reads += 1
    assert read["state"] == "verified", (read["state"], read["code"])
    assert read["reading"]["value"] == before, "The target reports another name"
    assert read["reading"]["blocked"] is None, read["reading"]["blocked"]
    applying = time.monotonic()
    edit = {"revision": read["reading"]["revision"], "value": after}
    saved = await request(harness, base, "changes", edit)
    assert saved["state"] == "verified", (saved["state"], saved["code"])
    assert saved["reading"]["value"] == after
    confirmed = time.monotonic()
    # The target restarts after a new name.
    await asyncio.sleep(RESTART_DELAY)
    return {
        "reads": reads,
        "read_seconds": round(applying - started, 1),
        "confirm_seconds": round(confirmed - applying, 1),
    }


async def reported_name(port: str) -> str:
    async with direct(port) as link:
        return (await inspect(link)).owner.long_name


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    theirs = argparse.Namespace(
        port=args.target_port,
        expect_name=args.target_expect_name,
        private_dir=args.target_private_dir,
    )
    sender, sender_report = await baseline(args)
    target, target_report = await baseline(theirs)
    # The run reads this radio over USB, but it qualifies the path over the mesh.
    target_report["transport"] = "mesh"
    report: dict[str, object] = {"sender": sender_report, "target": target_report}
    if sender.node == target.node:
        raise SystemExit("Both ports lead to the same radio. Nothing was written.")
    if sender.public_key not in target.section["security"].security.admin_key:
        raise SystemExit("The target does not list the sender as an administrator.")
    if not target_report["canonical_owner_id"]:
        raise SystemExit("BunnyUI can only read this target's name. Nothing was written.")
    original, temporary = target.section["lora"], joined(target, sender)
    report["target_joins_sender"] = original != temporary
    report["both_use_mqtt"] = uses_mqtt(sender) and uses_mqtt(target)
    if args.read_only:
        return {**report, "result": "read only"}
    if report["both_use_mqtt"]:
        # MQTT is faster than the radio path, and BunnyUI accepts no answer that used it.
        raise SystemExit("Turn off MQTT on one of the radios first. Nothing was written.")
    name = target.owner.long_name
    try:
        await retry(partial(write_section, args.target_port, target, temporary))
        workflow = Workflow(database, args.port, sender, directory, target)
        base = workflow.base + "/settings/remote"
        with open_harness(
            database, owner_management_service=workflow.services.owner_management
        ) as harness:
            async with workflow.connected(harness, base):
                report["rename"] = await rename(harness, base, name, args.temporary_name)
                seen = await reported_name(args.target_port)
                assert seen == args.temporary_name, "The target's own connection disagrees"
                report["restore"] = await rename(harness, base, args.temporary_name, name)
    finally:
        await asyncio.sleep(1)
        try:
            target_report["restored_directly"] = await retry(
                partial(put_back, args.target_port, target)
            )
            if target_report["restored_directly"]:
                await asyncio.sleep(RESTART_DELAY)
        finally:
            await retry(partial(write_section, args.target_port, target, original))
    sender_report["restored_directly"] = False
    await compare(args, sender, sender_report)
    await compare(theirs, target, target_report)
    passed = sender_report["result"] == target_report["result"] == "passed"
    return {**report, "result": "passed" if passed else "failed"}


if __name__ == "__main__":
    options = arguments(__doc__)
    options.add_argument(
        "--target-port", required=True, help="The target's /dev/serial/by-id/ path"
    )
    options.add_argument("--target-expect-name", required=True)
    options.add_argument("--target-private-dir", required=True, type=Path)
    options.add_argument("--temporary-name", default="BunnyUI name test")
    run(options, qualify)
