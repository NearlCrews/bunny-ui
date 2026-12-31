"""Source configuration and operational views, independent of infrastructure."""

import ipaddress
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, get_args, get_origin, get_type_hints
from uuid import NAMESPACE_URL, uuid5


class SourceError(ValueError):
    def __init__(self, code: str, status: int = 422) -> None:
        self.code, self.status = code, status
        super().__init__(code)


def identifier(value: str) -> None:
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:-]{0,119}", value):
        raise SourceError("invalid_identifier")


def node_number(value: str) -> int:
    if not re.fullmatch(r"![0-9a-fA-F]{8}", value):
        raise SourceError("invalid_native_node")
    number = int(value[1:], 16)
    if number in {0, 0xFFFFFFFF}:
        raise SourceError("invalid_native_node")
    return number


def mesh_node_id(network_id: str, native_id: int) -> str:
    return "node-" + uuid5(NAMESPACE_URL, f"hoptrellis:meshtastic:{network_id}:{native_id:08x}").hex


def effective_source_state(
    *,
    enabled: bool,
    generation: int,
    observed_generation: int | None,
    state: str,
    observed_at: datetime | None,
    now: datetime,
) -> str:
    if not enabled:
        return "disabled"
    active = {"connected", "subscribed", "limited", "connecting", "handshake", "capacity_wait"}
    if observed_generation != generation or (
        state in active
        and (observed_at is None or not timedelta(0) <= now - observed_at <= timedelta(seconds=90))
    ):
        return "unknown"
    return state


def validate_topics(topics: tuple[str, ...]) -> None:
    if not 1 <= len(topics) <= 16 or len(set(topics)) != len(topics):
        raise SourceError("invalid_mqtt_topics")
    for topic in topics:
        if not 1 <= len(topic.encode()) <= 256 or topic.startswith("$"):
            raise SourceError("invalid_mqtt_topics")
        levels = topic.split("/")
        if not levels[0] or any(not level for level in levels):
            raise SourceError("invalid_mqtt_topics")
        if any(ord(char) < 32 or ord(char) == 127 for char in topic):
            raise SourceError("invalid_mqtt_topics")
        if any(
            ("+" in level and level != "+")
            or ("#" in level and (level != "#" or index != len(levels) - 1))
            for index, level in enumerate(levels)
        ):
            raise SourceError("invalid_mqtt_topics")
        if topic in {"#", "+"}:
            raise SourceError("invalid_mqtt_topics")


def subscriptions(topics: Iterable[str]) -> tuple[str, ...]:
    """Add everything below each topic.

    A radio publishes below the root topic that its owner knows, so the root alone would never
    match a packet. `a/#` also matches `a` itself.
    """
    return tuple(dict.fromkeys(topic if topic.endswith("#") else f"{topic}/#" for topic in topics))


@dataclass(frozen=True)
class Network:
    id: str
    name: str
    protocol: str = "meshtastic"


@dataclass(frozen=True)
class MqttSettings:
    name: str
    network_id: str
    hostname: str
    topics: tuple[str, ...]
    port: int = 8883
    tls: bool = True
    allow_insecure: bool = False
    enabled: bool = False
    ingress_per_second: int = 100

    def __post_init__(self) -> None:
        if not 1 <= len(self.name.strip()) <= 120 or any(ord(c) < 32 for c in self.name):
            raise SourceError("invalid_source_name")
        identifier(self.network_id)
        try:
            ipaddress.ip_address(self.hostname)
            valid_host = True
        except ValueError:
            valid_host = bool(
                re.fullmatch(
                    r"(?=.{1,253}$)[a-zA-Z0-9](?:[a-zA-Z0-9.-]*[a-zA-Z0-9])?", self.hostname
                )
            )
        if not valid_host or not 1 <= self.port <= 65535:
            raise SourceError("invalid_broker_address")
        if not self.tls and not self.allow_insecure:
            raise SourceError("insecure_broker_not_confirmed")
        if not 1 <= self.ingress_per_second <= 1000:
            raise SourceError("invalid_ingress_limit")
        validate_topics(self.topics)


@dataclass(frozen=True)
class SourceHealth:
    state: str = "disabled"
    last_received_at: datetime | None = None
    received: int = 0
    decoded: int = 0
    opaque: int = 0
    invalid: int = 0
    dropped: int = 0
    reconnects: int = 0
    spool_records: int = 0
    note: str = "Observation only. No command path."
    code: str | None = None
    recorded_loss: int = 0
    radio_node_id: str | None = None
    radio_firmware: str | None = None
    radio_hop_limit: int | None = None
    radio_tx_enabled: bool | None = None
    radio_channel_indices: tuple[int, ...] = ()
    # The name of each channel by its index. A key never leaves the radio session.
    radio_channel_names: dict[str, str] = field(default_factory=lambda: dict[str, str]())
    # The name of the modem preset, or None for unknown or custom modem settings.
    radio_modem_preset: str | None = None
    # What the radio last told its own session, not what a node claimed over the mesh.
    radio_channel_utilization: float | None = None
    radio_channel_utilization_at: datetime | None = None
    # Whatever the radio sends on these channels also goes to its MQTT server.
    mqtt_uplink_channels: tuple[int, ...] = ()
    mqtt_command_channels: tuple[int, ...] = ()
    mqtt_command_reason: str | None = None
    mqtt_proxy_state: str = "disabled"
    mqtt_proxy_code: str | None = None
    transport: str | None = None
    slow_operations: int = 0
    last_operation_seconds: float | None = None
    radio_verified_at: datetime | None = None
    failure_detected_at: datetime | None = None
    probe_active: bool = False
    probe_coverage_limited: bool = False
    probe_started_at: datetime | None = None
    probe_duration_seconds: float | None = None
    demotion_counts: dict[str, int] = field(default_factory=lambda: dict[str, int]())
    snapshot_suppressed: int = 0
    unusable_snapshots: int = 0
    radio_time_untrusted: bool = False
    # Received live or delayed packet records. Copies count separately, and cached
    # contacts and local status never count, so this is not proof of RF coverage.
    traffic_received: int = 0
    radio_board: int | str | None = None
    radio_firmware_reported_at: datetime | None = None
    radio_role: int | str | None = None


def _health_fields(kind: type) -> tuple[str, ...]:
    """Name the fields that JSON cannot hold as they are, so that no list can miss one."""
    types = get_type_hints(SourceHealth)
    return tuple(
        name for name, type_ in types.items() if kind in (get_origin(type_), *get_args(type_))
    )


HEALTH_TIMES = _health_fields(datetime)
HEALTH_TUPLES = _health_fields(tuple)


@dataclass(frozen=True)
class RadioHealth(SourceHealth):
    """What a direct radio session reports to the storage. No view of a source contains the key."""

    # It differs between any two LoRa settings that change a link. None means unknown.
    radio_settings_key: str | None = field(default=None, repr=False)

    @classmethod
    def of(cls, health: SourceHealth, settings_key: str | None) -> RadioHealth:
        values: dict[str, Any] = {**vars(health), "radio_settings_key": settings_key}
        return cls(**values)


@dataclass(frozen=True)
class MqttSource:
    id: str
    revision: int
    client_id: str
    settings: MqttSettings
    credentials_set: bool
    health: SourceHealth = field(default_factory=SourceHealth)


@dataclass(frozen=True)
class Channel:
    id: str
    network_id: str
    name: str
    mode: str
    revision: int
    key_set: bool


@dataclass(frozen=True)
class Enrollment:
    node_id: str
    native_id: str
    network_id: str
    source_id: str
    watched: bool


@dataclass(frozen=True)
class SourceMutation:
    id: str
    revision: int
    work_id: str


@dataclass(frozen=True)
class NodeMetric:
    name: str
    value: float
    unit: str
    received_at: datetime | None
    source_id: str
    ingest_class: str = "live"
    age_unknown: bool = False


@dataclass(frozen=True)
class NodeData:
    node_id: str
    native_id: str
    identity_state: str
    notes: tuple[str, ...]
    telemetry: tuple[NodeMetric, ...]
    latest_metadata_at: datetime | None


@dataclass(frozen=True)
class SourceCheck:
    id: str
    source_id: str
    revision: int
    state: str
    code: str | None = None
