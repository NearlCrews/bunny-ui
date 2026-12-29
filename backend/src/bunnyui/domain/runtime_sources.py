"""Immutable source launch configuration shared by runtime ports."""

from dataclasses import dataclass, field
from datetime import datetime

from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import MqttSettings


@dataclass(frozen=True)
class RuntimeChannel:
    id: str
    name: str
    mode: str
    secret: SealedSecret = field(repr=False)


@dataclass(frozen=True)
class RuntimeSource:
    id: str
    revision: int
    generation: int
    client_id: str
    settings: MqttSettings | DirectSettings | MeshCoreSettings
    credentials: SealedSecret | None = field(repr=False)
    channels: tuple[RuntimeChannel, ...] = field(repr=False)
    epoch: str | None = None


@dataclass(frozen=True)
class RuntimeCheck:
    id: str
    source_id: str
    revision: int
    expires_at: datetime
