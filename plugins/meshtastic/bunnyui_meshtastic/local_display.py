"""Read or change how long the display of the radio at the other end of the link stays on.

The firmware answers a changed timeout, saves it, and restarts a few seconds later.
"""

from bunnyui.domain.display_timeouts import valid_display_timeout

from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2
from bunnyui_meshtastic.local_section import LocalSectionExchange


class LocalDisplayExchange(LocalSectionExchange[config_pb2.Config.DisplayConfig]):
    request = admin_pb2.AdminMessage.ConfigType.DISPLAY_CONFIG
    restarts = True

    def _require(self, value: int) -> None:
        if not valid_display_timeout(value):
            raise ValueError("invalid_display_timeout")

    def _part(self, config: config_pb2.Config) -> config_pb2.Config.DisplayConfig | None:
        return config.display if config.HasField("display") else None

    def _get(self, section: config_pb2.Config.DisplayConfig) -> int:
        return section.screen_on_secs

    def _set(self, section: config_pb2.Config.DisplayConfig, value: int) -> None:
        section.screen_on_secs = value
