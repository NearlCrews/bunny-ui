"""Explicit MeshCore source configuration without transport or host dependencies."""

import re
from dataclasses import dataclass, field
from typing import Literal

from bunnyui.domain.radio_settings import (
    RadioTransport,
    validate_radio_endpoint,
    validate_radio_label,
    validate_radio_limits,
)
from bunnyui.domain.sources import SourceError, SourceHealth

MeshCoreSourceType = Literal["companion", "repeater_log", "repeater_status"]
# Canonical IDs contain "meshcore:", the network, ":", and a 64-character key.
MAX_MESHCORE_NETWORK_ID_LENGTH = 46

_CAPABILITIES: dict[MeshCoreSourceType, tuple[str, ...]] = {
    "companion": ("observe", "traffic", "signal", "contacts"),
    # A repeater's raw log line has no RSSI or SNR.
    "repeater_log": ("observe", "traffic", "local_status"),
    # A stock repeater does not stream packets.
    "repeater_status": ("observe", "local_status"),
}


def meshcore_public_key(value: str) -> str:
    """Return a complete public key in its canonical lowercase form."""
    if not re.fullmatch(r"[0-9a-fA-F]{64}", value) or int(value, 16) == 0:
        raise SourceError("invalid_meshcore_public_key")
    return value.lower()


@dataclass(frozen=True)
class MeshCoreSettings:
    name: str
    network_id: str
    source_type: MeshCoreSourceType
    transport: RadioTransport
    endpoint: str
    expected_public_key: str
    port: int = 5000
    baudrate: int = 115200
    enabled: bool = False
    ingress_per_second: int = 100
    operation_timeout_seconds: float = 15
    handshake_timeout_seconds: float = 90

    def __post_init__(self) -> None:
        validate_radio_label(self.name, self.network_id)
        if len(self.network_id) > MAX_MESHCORE_NETWORK_ID_LENGTH:
            raise SourceError("meshcore_network_id_limit")
        validate_radio_endpoint(
            self.transport, self.endpoint, port=self.port, baudrate=self.baudrate
        )
        validate_radio_limits(
            ingress_per_second=self.ingress_per_second,
            operation_timeout_seconds=self.operation_timeout_seconds,
            handshake_timeout_seconds=self.handshake_timeout_seconds,
        )
        object.__setattr__(
            self, "expected_public_key", meshcore_public_key(self.expected_public_key)
        )
        if self.source_type not in _CAPABILITIES:
            raise SourceError("invalid_meshcore_source_type")
        if self.source_type != "companion" and self.transport == "ble":
            # The repeater firmware exposes its command line only as a serial console.
            raise SourceError("meshcore_repeater_bluetooth_unsupported")

    @property
    def expected_node_id(self) -> str:
        """Identify the physical radio for ownership locks."""
        return "meshcore:" + self.expected_public_key

    @property
    def capabilities(self) -> tuple[str, ...]:
        """Report what this mode can observe, not what the protocol could offer."""
        return _CAPABILITIES[self.source_type]

    @property
    def observes_traffic(self) -> bool:
        return "traffic" in self.capabilities


@dataclass(frozen=True)
class MeshCoreSource:
    id: str
    revision: int
    settings: MeshCoreSettings
    health: SourceHealth = field(default_factory=SourceHealth)
    # Computed from the settings. An omitted value is derived, and never means "none".
    capabilities: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.capabilities:
            object.__setattr__(self, "capabilities", self.settings.capabilities)
        elif self.capabilities != self.settings.capabilities:
            raise SourceError("invalid_meshcore_capabilities")
