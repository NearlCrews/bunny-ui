"""Supported source setup, write-only credentials, and watched node identities."""

from typing import Annotated, Literal

from bunnyui.api.context import Context, mutation_policy, policy, request_key
from bunnyui.domain.auth import Principal
from bunnyui.domain.direct_sources import DirectSettings, DirectSource
from bunnyui.domain.meshcore_sources import (
    MAX_MESHCORE_NETWORK_ID_LENGTH,
    MeshCoreSettings,
    MeshCoreSource,
)
from bunnyui.domain.observations import WorkReceipt
from bunnyui.domain.sources import (
    Channel,
    Enrollment,
    MqttSettings,
    MqttSource,
    Network,
    NodeData,
    SourceCheck,
    SourceError,
    SourceMutation,
)
from bunnyui.services.auth import actor_id
from bunnyui.services.sources import SourceService
from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StrictInt


class StrictInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NetworkInput(StrictInput):
    name: str = Field(min_length=1, max_length=120)
    protocol: Literal["meshtastic", "meshcore"] = "meshtastic"


class BrokerCredentialsInput(StrictInput):
    username: SecretStr = Field(max_length=256)
    password: SecretStr = Field(max_length=4096)


class MqttSourceInput(StrictInput):
    name: str = Field(min_length=1, max_length=120)
    network_id: str = Field(min_length=1, max_length=120)
    hostname: str = Field(min_length=1, max_length=253)
    topics: list[str] = Field(min_length=1, max_length=16)
    port: int = Field(default=8883, ge=1, le=65535)
    tls: bool = True
    allow_insecure: bool = False
    enabled: bool = False
    ingress_per_second: int = Field(default=100, ge=1, le=1000)
    credentials: BrokerCredentialsInput | None = None
    revision: int | None = Field(default=None, ge=1)

    def settings(self) -> MqttSettings:
        return MqttSettings(
            self.name,
            self.network_id,
            self.hostname,
            tuple(self.topics),
            self.port,
            self.tls,
            self.allow_insecure,
            self.enabled,
            self.ingress_per_second,
        )

    def credential_values(self) -> tuple[str, str] | None:
        return (
            (
                self.credentials.username.get_secret_value(),
                self.credentials.password.get_secret_value(),
            )
            if self.credentials
            else None
        )


class ChannelInput(StrictInput):
    name: str = Field(min_length=1, max_length=32)
    key: SecretStr = Field(min_length=1, max_length=128)
    mode: Literal["aes_ctr", "aes_ccm"] = "aes_ctr"
    revision: int | None = Field(default=None, ge=1)


class DirectSourceInput(StrictInput):
    name: str = Field(min_length=1, max_length=120)
    network_id: str = Field(min_length=1, max_length=120)
    transport: Literal["serial", "tcp", "ble"]
    endpoint: str = Field(min_length=1, max_length=253)
    expected_node_id: str = Field(pattern=r"^![0-9a-fA-F]{8}$")
    # Strict numbers reject JSON true, which lax validation would read as 1.
    port: int = Field(default=4403, ge=1, le=65535, strict=True)
    baudrate: Literal[9600, 38400, 57600, 115200] = 115200
    enabled: bool = False
    mqtt_command_radio: bool = Field(default=False, strict=True)
    mqtt_proxy_enabled: bool = Field(default=False, strict=True)
    mqtt_proxy_broker: str = Field(default="", max_length=260)
    mqtt_proxy_allow_insecure: bool = Field(default=False, strict=True)
    ingress_per_second: int = Field(default=100, ge=1, le=1000, strict=True)
    operation_timeout_seconds: float = Field(
        default=15, ge=2, le=60, allow_inf_nan=False, strict=True
    )
    handshake_timeout_seconds: float = Field(
        default=90, ge=15, le=300, allow_inf_nan=False, strict=True
    )
    revision: StrictInt | None = Field(default=None, ge=1)

    def settings(self) -> DirectSettings:
        return DirectSettings(**self.model_dump(exclude={"revision"}))


class MeshCoreSourceInput(StrictInput):
    name: str = Field(min_length=1, max_length=120)
    network_id: str = Field(min_length=1, max_length=MAX_MESHCORE_NETWORK_ID_LENGTH)
    source_type: Literal["companion", "repeater_log", "repeater_status"]
    transport: Literal["serial", "tcp", "ble"]
    endpoint: str = Field(min_length=1, max_length=253)
    expected_public_key: str = Field(pattern=r"^[0-9a-fA-F]{64}$")
    port: int = Field(default=5000, ge=1, le=65535, strict=True)
    baudrate: Literal[9600, 38400, 57600, 115200] = 115200
    enabled: bool = False
    ingress_per_second: int = Field(default=100, ge=1, le=1000, strict=True)
    operation_timeout_seconds: float = Field(
        default=15, ge=2, le=60, allow_inf_nan=False, strict=True
    )
    handshake_timeout_seconds: float = Field(
        default=90, ge=15, le=300, allow_inf_nan=False, strict=True
    )
    revision: StrictInt | None = Field(default=None, ge=1)

    def settings(self) -> MeshCoreSettings:
        return MeshCoreSettings(**self.model_dump(exclude={"revision"}))


class EnrollmentInput(StrictInput):
    native_id: str = Field(pattern=r"^![0-9a-fA-F]{8}$")


class PositionOverrideInput(StrictInput):
    longitude: float = Field(ge=-180, le=180, allow_inf_nan=False)
    latitude: float = Field(ge=-90, le=90, allow_inf_nan=False)


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    admin = context.require("admin")
    observe = context.require("observe:read")

    def service() -> SourceService:
        if context.sources is None:
            raise SourceError("source_service_unavailable", 503)
        return context.sources

    @routes.get(
        "/direct/sources", response_model=tuple[DirectSource, ...], openapi_extra=policy("admin")
    )
    def direct_sources(
        _principal: Annotated[Principal, Depends(admin)],
    ) -> tuple[DirectSource, ...]:
        return service().direct_sources()

    @routes.post(
        "/direct/sources",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra={
            **mutation_policy("admin"),
            "x-conditional-permission": {
                "permission": "radio:command",
                "when": "mqtt_command_radio or mqtt_proxy_enabled is true",
            },
        },
    )
    def create_direct_source(
        body: DirectSourceInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> SourceMutation:
        if body.revision is not None:
            raise SourceError("invalid_revision")
        return service().save_direct_source(
            body.settings(),
            actor_id(principal),
            request_key(principal, request, "direct.create"),
            allow_command_controls="radio:command" in principal.permissions,
        )

    @routes.put(
        "/direct/sources/{id}",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra={
            **mutation_policy("admin"),
            "x-conditional-permission": {
                "permission": "radio:command",
                "when": (
                    "the saved or submitted source enables mqtt_command_radio or mqtt_proxy_enabled"
                ),
            },
        },
    )
    def update_direct_source(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: DirectSourceInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> SourceMutation:
        if body.revision is None:
            raise SourceError("revision_required")
        return service().save_direct_source(
            body.settings(),
            actor_id(principal),
            request_key(principal, request, "direct.update:" + id),
            id,
            body.revision,
            allow_command_controls="radio:command" in principal.permissions,
        )

    @routes.get(
        "/meshcore/sources",
        response_model=tuple[MeshCoreSource, ...],
        openapi_extra=policy("admin"),
    )
    def meshcore_sources(
        _principal: Annotated[Principal, Depends(admin)],
    ) -> tuple[MeshCoreSource, ...]:
        return service().meshcore_sources()

    @routes.post(
        "/meshcore/sources",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def create_meshcore_source(
        body: MeshCoreSourceInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> SourceMutation:
        if body.revision is not None:
            raise SourceError("invalid_revision")
        return service().save_meshcore_source(
            body.settings(), actor_id(principal), request_key(principal, request, "meshcore.create")
        )

    @routes.put(
        "/meshcore/sources/{id}",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def update_meshcore_source(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: MeshCoreSourceInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> SourceMutation:
        if body.revision is None:
            raise SourceError("revision_required")
        return service().save_meshcore_source(
            body.settings(),
            actor_id(principal),
            request_key(principal, request, "meshcore.update:" + id),
            id,
            body.revision,
        )

    @routes.delete(
        "/sources/{id}",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra={
            **mutation_policy("admin"),
            "x-conditional-permission": {
                "permission": "radio:command",
                "when": "the saved source enables mqtt_command_radio or mqtt_proxy_enabled",
            },
        },
    )
    def delete_source(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
        revision: Annotated[int, Query(ge=1, lt=2**31)],
    ) -> SourceMutation:
        return service().delete_source(
            id,
            revision,
            actor_id(principal),
            request_key(principal, request, "source.delete:" + id),
            allow_command_controls="radio:command" in principal.permissions,
        )

    @routes.get(
        "/networks", response_model=tuple[Network, ...], openapi_extra=policy("observe:read")
    )
    def networks(_principal: Annotated[Principal, Depends(observe)]) -> tuple[Network, ...]:
        return service().networks()

    @routes.post(
        "/networks", response_model=Network, status_code=201, openapi_extra=mutation_policy("admin")
    )
    def create_network(
        body: NetworkInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> Network:
        return service().create_network(
            body.name,
            actor_id(principal),
            request_key(principal, request, "network.create"),
            body.protocol,
        )

    @routes.get(
        "/mqtt/sources", response_model=tuple[MqttSource, ...], openapi_extra=policy("admin")
    )
    def sources(_principal: Annotated[Principal, Depends(admin)]) -> tuple[MqttSource, ...]:
        return service().sources()

    @routes.post(
        "/mqtt/sources",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def create_source(
        body: MqttSourceInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> SourceMutation:
        if body.revision is not None:
            raise SourceError("invalid_revision")
        return service().save_source(
            body.settings(),
            body.credential_values(),
            actor_id(principal),
            request_key(principal, request, "source.create"),
        )

    @routes.put(
        "/mqtt/sources/{id}",
        response_model=SourceMutation,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def update_source(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: MqttSourceInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> SourceMutation:
        if body.revision is None:
            raise SourceError("revision_required")
        return service().save_source(
            body.settings(),
            body.credential_values(),
            actor_id(principal),
            request_key(principal, request, "source.update:" + id),
            id,
            body.revision,
        )

    @routes.get(
        "/networks/{id}/channels", response_model=tuple[Channel, ...], openapi_extra=policy("admin")
    )
    def channels(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        _principal: Annotated[Principal, Depends(admin)],
    ) -> tuple[Channel, ...]:
        return service().channels(id)

    @routes.put(
        "/networks/{id}/channels",
        response_model=Channel,
        openapi_extra=mutation_policy("admin"),
    )
    def save_channel(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: ChannelInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Channel:
        return service().save_channel(
            id,
            body.name,
            body.key.get_secret_value(),
            body.mode,
            actor_id(principal),
            request_key(principal, request, "channel.save:" + id),
            body.revision,
        )

    @routes.post(
        "/mqtt/sources/{id}/nodes",
        response_model=Enrollment,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def enroll(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: EnrollmentInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Enrollment:
        return service().enroll(
            id,
            body.native_id,
            actor_id(principal),
            request_key(principal, request, "node.enroll:" + id),
        )

    @routes.get("/nodes/{id}/data", response_model=NodeData, openapi_extra=policy("observe:read"))
    def node_data(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        _principal: Annotated[Principal, Depends(observe)],
    ) -> NodeData:
        return service().node_data(id)

    @routes.post(
        "/mqtt/sources/{id}/checks",
        response_model=SourceCheck,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def check_source(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> SourceCheck:
        return service().enqueue_check(
            id, actor_id(principal), request_key(principal, request, "source.check:" + id)
        )

    @routes.get("/mqtt/checks/{id}", response_model=SourceCheck, openapi_extra=policy("admin"))
    def source_check(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        _principal: Annotated[Principal, Depends(admin)],
    ) -> SourceCheck:
        return service().check(id)

    @routes.put(
        "/nodes/{id}/position-override",
        response_model=WorkReceipt,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def set_position(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        body: PositionOverrideInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> WorkReceipt:
        return service().override_position(
            id,
            body.longitude,
            body.latitude,
            actor_id(principal),
            request_key(principal, request, "position.set:" + id),
        )

    @routes.delete(
        "/nodes/{id}/position-override",
        response_model=WorkReceipt,
        status_code=202,
        openapi_extra=mutation_policy("admin"),
    )
    def clear_position(
        id: Annotated[str, Path(min_length=1, max_length=120)],
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> WorkReceipt:
        return service().override_position(
            id,
            None,
            None,
            actor_id(principal),
            request_key(principal, request, "position.clear:" + id),
        )

    return routes
