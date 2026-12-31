"""Qualify the modem preset workflow on one physical Meshtastic radio over USB.

The run moves the radio to another preset for less than a minute, restores the original one, and
compares the radio's settings with a private baseline. The radio leaves its mesh meanwhile. See
README.md in this directory before you run it.
"""

import argparse
from pathlib import Path

from bunnyui.domain.modem_presets import CUSTOM, OFFERED
from bunnyui.storage.database import Database
from bunnyui_meshtastic.generated.meshtastic import config_pb2
from bunnyui_meshtastic.local_preset import LocalPresetExchange
from usb_radio import Radio, arguments, change_and_restore, run


def saved_preset(radio: Radio) -> int:
    lora = config_pb2.Config.FromString(radio.settings["config.lora"]).lora
    preset = lora.modem_preset if lora.use_preset else CUSTOM
    if preset not in OFFERED:
        raise SystemExit("BunnyUI can only read this radio's preset. Nothing was written.")
    return preset


async def qualify(
    args: argparse.Namespace, database: Database, directory: Path
) -> dict[str, object]:
    return await change_and_restore(
        args,
        database,
        directory,
        "preset",
        LocalPresetExchange,
        saved_preset,
        args.temporary_preset,
    )


if __name__ == "__main__":
    options = arguments(__doc__)
    options.add_argument(
        "--temporary-preset",
        type=int,
        choices=OFFERED,
        default=config_pb2.Config.LoRaConfig.MEDIUM_FAST,
    )
    run(options, qualify)
