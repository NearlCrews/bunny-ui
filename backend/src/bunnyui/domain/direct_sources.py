"""Explicit direct-radio configuration without transport or host dependencies."""

from dataclasses import dataclass, field

from bunnyui.domain.mqtt_proxy import broker_authority
from bunnyui.domain.radio_settings import (
    RadioTransport,
    validate_radio_endpoint,
    validate_radio_label,
    validate_radio_limits,
)
from bunnyui.domain.sources import SourceError, SourceHealth, node_number


@dataclass(frozen=True)
class DirectSettings:
    name: str
    network_id: str
    transport: RadioTransport
    endpoint: str
    expected_node_id: str
    port: int = 4403
    baudrate: int = 115200
    enabled: bool = False
    ingress_per_second: int = 100
    operation_timeout_seconds: float = 15
    handshake_timeout_seconds: float = 90
    mqtt_command_radio: bool = False
    mqtt_proxy_enabled: bool = False
    mqtt_proxy_broker: str = ""
    mqtt_proxy_allow_insecure: bool = False

    def __post_init__(self) -> None:
        validate_radio_label(self.name, self.network_id)
        node_number(self.expected_node_id)
        if self.mqtt_proxy_enabled and not self.mqtt_proxy_broker:
            raise SourceError("proxy_broker_required")
        if self.mqtt_proxy_broker:
            broker_authority(self.mqtt_proxy_broker, tls=True)
        object.__setattr__(self, "expected_node_id", self.expected_node_id.lower())
        validate_radio_endpoint(
            self.transport, self.endpoint, port=self.port, baudrate=self.baudrate
        )
        validate_radio_limits(
            ingress_per_second=self.ingress_per_second,
            operation_timeout_seconds=self.operation_timeout_seconds,
            handshake_timeout_seconds=self.handshake_timeout_seconds,
        )


@dataclass(frozen=True)
class DirectSource:
    id: str
    revision: int
    settings: DirectSettings
    health: SourceHealth = field(default_factory=SourceHealth)
