"""Qualify the reading of a MeshCore repeater's name over USB. The run changes nothing.

It reads the repeater's identity and name on the console, reads the name again through the HTTP
API and the production collector, and compares both. See README.md in this directory.
"""

import argparse
import asyncio
from dataclasses import replace
from pathlib import Path

from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.storage.database import Database
from bunnyui_meshcore.repeater import BOARD, NAME, PUBLIC_KEY, ROLE, VERSION
from bunnyui_meshcore.transport import MeshCoreLink, open_link
from usb_radio import (
    OBSERVATION_KEY,
    ORIGIN,
    SOURCE,
    Config,
    HmacObservationFingerprinter,
    HpkeSecretOpener,
    MappingPrivateKeys,
    ObservationSpool,
    OwnerQualification,
    PostgresSourceRepository,
    RuntimeState,
    SourceCollectorContext,
    SourceRuntimeRepository,
    SourceService,
    compose,
    enroll,
    eventually,
    open_harness,
    post,
    project,
    receipt,
    run,
)

UNKNOWN_KEY = "01" * 32


async def ask(link: MeshCoreLink, query: str) -> str:
    """Send one of the console's read commands. Packet logs can arrive before the reply."""
    await link.write(query.encode() + b"\r")
    async with asyncio.timeout(10):
        while True:
            text = (await link.read()).decode("utf-8", "replace").strip()
            if text.startswith("-> "):
                return text.removeprefix("-> ").removeprefix("> ")


async def identify(port: str) -> dict[str, str]:
    settings = MeshCoreSettings(
        "Qualification repeater", "fixture", "repeater_status", "serial", port, UNKNOWN_KEY
    )
    async with open_link(settings) as link:
        # Opening the port can restart a board, which then loses the first command.
        for remaining in (3, 2, 1, 0):
            try:
                await ask(link, VERSION)
                break
            except TimeoutError:
                if not remaining:
                    raise
        return {query: await ask(link, query) for query in (VERSION, BOARD, ROLE, PUBLIC_KEY, NAME)}


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    found = await identify(args.port)
    firmware = found[VERSION].partition(" (Build")[0]
    report: dict[str, object] = {
        "transport": "serial",
        "board": found[BOARD],
        "firmware": firmware,
        "role": found[ROLE],
    }
    if found[ROLE] != "repeater":
        raise SystemExit("This radio is not a MeshCore repeater.")
    if args.read_only:
        return {**report, "result": "read only"}
    tested = OwnerQualification("serial", found[BOARD], firmware, found[ROLE])
    config = Config(
        database.engine.url,
        "fixture",
        fixture_mode=False,
        tested_radios={"name": {tested: None}},
        serial_devices=(args.port,),
    )
    services = compose(config, database)
    with database.session() as session:
        state = session.get_one(RuntimeState, 1)
        state.fixture_mode = state.transmissions_paused = False
    sources = SourceService(PostgresSourceRepository(database), None)
    network = sources.create_network(
        "Qualification mesh", "fixture", "network", protocol="meshcore"
    )
    settings = MeshCoreSettings(
        "Qualification repeater",
        network.id,
        "repeater_status",
        "serial",
        args.port,
        found[PUBLIC_KEY],
    )
    saved = sources.save_meshcore_source(settings, "fixture", "save", source_id=SOURCE)
    sources.save_meshcore_source(
        replace(settings, enabled=True),
        "fixture",
        "enable",
        source_id=SOURCE,
        revision=saved.revision,
    )
    collector = services.source_providers.create_collector(
        SourceCollectorContext(
            config,
            database,
            source := SourceRuntimeRepository(database).start_generation(SOURCE, 2),
            HpkeSecretOpener(MappingPrivateKeys({})),
            ObservationSpool(directory, epoch=source.epoch),
            lambda: True,
            HmacObservationFingerprinter(OBSERVATION_KEY, "fixture"),
        )
    )
    base = f"/nodes/meshcore:{network.id}:{found[PUBLIC_KEY].lower()}/management/settings/name"
    stop = asyncio.Event()
    with open_harness(database, owner_management_service=services.owner_management) as harness:
        task = asyncio.create_task(collector.run(stop, lambda: None))
        try:

            def ready() -> bool:
                project(database)
                reply = harness.get(base + "/enrollment")
                return (
                    reply.status_code == 200
                    and reply.json()["qualified"]
                    and reply.json()["reason"] is None
                )

            await eventually(ready, 75)
            enroll(harness, base, True)
            job = post(harness, base + "/reads", {"source_id": SOURCE}, 202)
            read = await receipt(harness, job)
            edit = {
                "source_id": SOURCE,
                "revision": read["reading"]["revision"] if read["reading"] else "0" * 64,
                "value": "BunnyUI name test",
            }
            refused = harness.client.post(
                "/api/v1" + base + "/previews", headers={"Origin": ORIGIN}, json=edit
            )
        finally:
            stop.set()
            await asyncio.wait_for(task, 20)
    report["state"], report["code"] = read["state"], read["code"]
    report["name_matches"] = bool(read["reading"]) and read["reading"]["value"] == found[NAME]
    report["change_refused"] = 400 <= refused.status_code < 500
    report["refusal"] = refused.json().get("code")
    again = await identify(args.port)
    report["identity_and_name_identical"] = again == found
    passed = (
        read["state"] == "verified"
        and report["name_matches"]
        and report["change_refused"]
        and report["identity_and_name_identical"]
    )
    return {**report, "result": "passed" if passed else "failed"}


if __name__ == "__main__":
    options = argparse.ArgumentParser(description=__doc__)
    options.add_argument("--port", required=True, help="The radio's /dev/serial/by-id/ path")
    options.add_argument("--pause-container", help="A container to stop for the length of the run")
    options.add_argument("--read-only", action="store_true", help="Stop after the identity")
    run(options, qualify)
