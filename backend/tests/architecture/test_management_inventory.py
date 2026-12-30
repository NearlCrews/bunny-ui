"""An upstream setting must be accounted for before the management catalog can advance."""

import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import TYPE_CHECKING

from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    channel_pb2,
    config_pb2,
    mesh_pb2,
    module_config_pb2,
)
from google.protobuf.descriptor import Descriptor

if TYPE_CHECKING:
    from google._upb._message import Descriptor as NativeDescriptor

INVENTORY = Path(__file__).resolve().parents[3] / "docs/plans/node-management"


def members(message: Descriptor | NativeDescriptor) -> Iterator[str]:
    for field in message.fields:
        yield field.name
        if field.message_type is not None:
            yield from members(field.message_type)


def rows(section: str) -> dict[str, str]:
    return {
        label.strip().casefold(): text
        for label, text in re.findall(r"^\| ([^|]+) \| (.+) \|$", section, re.MULTILINE)
    }


def symbols(text: str) -> set[str]:
    return set(re.findall(r"`([a-z][a-z_0-9]*)`", text))


def test_meshtastic_review_covers_the_pinned_configuration_sections() -> None:
    doc = (INVENTORY / "meshtastic.md").read_text()
    aliases = {
        "neighbor_info": "neighbor information",
        "sessionkey": "session key",
        "statusmessage": "status message",
        "store_forward": "store and forward",
    }
    for schema, heading in (
        (config_pb2.Config.DESCRIPTOR, "Radio configuration"),
        (module_config_pb2.ModuleConfig.DESCRIPTOR, "Module configuration"),
    ):
        section = doc.split(f"### {heading}\n")[1].split("\n### ")[0]
        inventory = rows(section)
        for field in schema.fields:
            assert field.message_type is not None
            label = aliases.get(field.name, field.name.replace("_", " "))
            description = inventory[label]
            if field.name == "device_ui":
                description += section.split("Device UI nested fields")[1].split("\n\n")[0]
            if field.name == "mesh_beacon":
                # The offered channel embeds the same ChannelSettings message as a normal slot.
                description += rows(doc)["channelsettings"]
            missing = set(members(field.message_type)) - symbols(description)
            assert not missing, (field.full_name, missing)


def test_meshtastic_review_includes_admin_owner_and_channel_fields() -> None:
    doc = (INVENTORY / "meshtastic.md").read_text()
    for field in admin_pb2.AdminMessage.DESCRIPTOR.fields:
        assert re.search(rf"\b{field.name}\b", doc), field.name
    inventory = rows(doc.split("### Owner and channels\n")[1].split("\n### ")[0])
    assert not set(members(mesh_pb2.User.DESCRIPTOR)) - symbols(inventory["owner record"])
    assert not set(members(channel_pb2.Channel.DESCRIPTOR)) - symbols(
        inventory["channel"] + inventory["channelsettings"]
    )


def test_meshcore_review_accounts_for_each_companion_command_once() -> None:
    # This is the command registry of the pinned client. Reply packet IDs are a distinct space.
    from meshcore import packets

    doc = (INVENTORY / "meshcore.md").read_text()
    table = doc.split("## Companion binary operation inventory")[1].split("## CLI settings")[0]
    commands = Counter(int(code) for label in rows(table) for code in re.findall(r"\b\d+\b", label))
    assert commands == Counter(member.value for member in packets.CommandType)
