"""Passive inventory of exact radio identities and the evidence for each one."""

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from bunnyui.domain.workspace import ProtocolName

Attachment = Literal["bound", "other"]


@dataclass(frozen=True)
class FleetFilters:
    search: str = ""
    protocol: ProtocolName | None = None
    network: str | None = None
    attachment: Attachment | None = None


@dataclass(frozen=True)
class FleetSource:
    source_id: str
    source_name: str
    transport: str
    kind: Literal["connection", "observation"]
    state: str | None
    reported_at: datetime | None
    via_mqtt: bool = False


@dataclass(frozen=True)
class FleetFirmware:
    version: str
    source_id: str
    reported_at: datetime | None


@dataclass(frozen=True)
class FleetRadio:
    id: str
    name: str
    protocol: ProtocolName
    network_id: str
    native_id: str | None
    last_heard_at: datetime | None
    sources: tuple[FleetSource, ...]
    firmware_reports: tuple[FleetFirmware, ...]
    management: Literal["observation_only"] = "observation_only"
