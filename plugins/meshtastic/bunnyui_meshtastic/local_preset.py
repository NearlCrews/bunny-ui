"""Read or change the modem preset of the radio at the other end of the link.

The firmware switches to a new preset at once, without a restart. The link to BunnyUI is not a
radio path, so the same connection can check the change.
"""

from typing import cast

from bunnyui.domain.modem_presets import CUSTOM, OFFERED, REGIONAL

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2
from bunnyui_meshtastic.local_section import LocalSectionExchange

LoRa = config_pb2.Config.LoRaConfig


class LocalPresetExchange(LocalSectionExchange[LoRa]):
    request = admin_pb2.AdminMessage.ConfigType.LORA_CONFIG

    def _require(self, value: int) -> None:
        if value not in OFFERED:
            raise ValueError("invalid_modem_preset")

    def _part(self, config: config_pb2.Config) -> LoRa | None:
        return config.lora if config.HasField("lora") else None

    def _get(self, section: LoRa) -> int:
        return section.modem_preset if section.use_preset else CUSTOM

    def _set(self, section: LoRa, value: int) -> None:
        section.modem_preset = cast(LoRa.ModemPreset, value)

    def _blocked(self, section: LoRa) -> str | None:
        # The firmware would change the region together with a preset that belongs to one region.
        special = not section.use_preset or section.modem_preset >= REGIONAL
        return "owner_preset_read_only" if special else None
