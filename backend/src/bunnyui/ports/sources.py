"""Public source administration and receive submission boundaries."""

from typing import Protocol

from bunnyui.domain.direct_sources import DirectSettings, DirectSource
from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSource
from bunnyui.domain.observations import WorkReceipt
from bunnyui.domain.secrets import SealedSecret
from bunnyui.domain.sources import (
    Channel,
    Enrollment,
    MqttSettings,
    MqttSource,
    Network,
    NodeData,
    SourceCheck,
    SourceMutation,
)


class SourceRepository(Protocol):
    def networks(self) -> tuple[Network, ...]: ...
    def create_network(
        self, name: str, actor: str, request_key: str, protocol: str = "meshtastic"
    ) -> Network: ...
    def sources(self) -> tuple[MqttSource, ...]: ...
    def direct_sources(self) -> tuple[DirectSource, ...]: ...
    def save_direct_source(
        self,
        settings: DirectSettings,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation: ...
    def meshcore_sources(self) -> tuple[MeshCoreSource, ...]: ...
    def save_meshcore_source(
        self,
        settings: MeshCoreSettings,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
    ) -> SourceMutation: ...
    def save_source(
        self,
        settings: MqttSettings,
        secret: SealedSecret | None,
        actor: str,
        source_id: str,
        revision: int | None,
        request_key: str,
        secret_fingerprint: str | None,
        *,
        new_host_drops_secret: bool = False,
    ) -> SourceMutation: ...
    def delete_source(
        self,
        source_id: str,
        revision: int,
        actor: str,
        request_key: str,
        *,
        allow_command_controls: bool = False,
    ) -> SourceMutation: ...
    def channels(self, network_id: str) -> tuple[Channel, ...]: ...
    def save_channel(
        self,
        network_id: str,
        name: str,
        mode: str,
        secret: SealedSecret,
        actor: str,
        channel_id: str,
        revision: int | None,
        request_key: str,
        secret_fingerprint: str,
    ) -> Channel: ...
    def enroll(
        self, source_id: str, native_id: int, actor: str, request_key: str
    ) -> Enrollment: ...
    def node_data(self, node_id: str) -> NodeData: ...
    def enqueue_check(self, source_id: str, actor: str, request_key: str) -> SourceCheck: ...
    def check(self, check_id: str) -> SourceCheck: ...
    def override_position(
        self,
        node_id: str,
        longitude: float | None,
        latitude: float | None,
        actor: str,
        request_key: str,
    ) -> WorkReceipt: ...


class IngestionSink(Protocol):
    def append(self, delivery: IngestionDelivery) -> WorkReceipt: ...
