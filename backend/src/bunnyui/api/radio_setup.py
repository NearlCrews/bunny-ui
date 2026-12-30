"""The steps for a new radio, and for a mesh that BunnyUI hears over the internet."""

from typing import Annotated, Literal

from bunnyui.api.context import (
    Context,
    idempotency_key,
    mutation_policy,
    policy,
    request_key,
)
from bunnyui.api.schemas import Input
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.radio_setup import (
    REGIONS,
    RadioAddress,
    RadioCheck,
    RadioConnection,
    RadioSearch,
)
from bunnyui.services.radio_setup import RadioSetupService
from fastapi import APIRouter, Depends, Path, Request
from pydantic import Field, SecretStr, StrictBool, StrictInt

CheckId = Annotated[str, Path(min_length=1, max_length=36)]


class SearchInput(Input):
    transport: Literal["serial", "ble", "tcp"]


class RadioAddressInput(SearchInput):
    endpoint: Annotated[str, Field(min_length=1, max_length=253)]
    port: Annotated[StrictInt, Field(ge=1, le=65535)] = 4403
    baudrate: Literal[9600, 38400, 57600, 115200] = 115200


class PairingCodeInput(Input):
    code: Annotated[SecretStr, Field(min_length=6, max_length=16)]


class ConnectInput(Input):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    network_id: Annotated[str | None, Field(min_length=1, max_length=120)] = None


class ServerInput(Input):
    hostname: Annotated[str, Field(min_length=1, max_length=253)]
    port: Annotated[StrictInt, Field(ge=1, le=65535)] = 8883
    tls: StrictBool = True
    username: Annotated[SecretStr | None, Field(max_length=256)] = None
    password: Annotated[SecretStr | None, Field(max_length=4096)] = None


class ReplacedInput(Input):
    source_id: Annotated[str, Field(min_length=1, max_length=120)]
    revision: Annotated[StrictInt, Field(ge=1)]


class WatchInput(Input):
    region: Annotated[str, Field(json_schema_extra={"enum": list(REGIONS)}, max_length=20)]
    # A state, a country, or another part of the region that has its own topic.
    area: Annotated[str | None, Field(min_length=1, max_length=31)] = None
    # Without a server of their own, a person watches the public one of the Meshtastic project.
    server: ServerInput | None = None
    replaces: ReplacedInput | None = None
    network_id: Annotated[str | None, Field(min_length=1, max_length=120)] = None


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/radio-setup")
    admin = context.require("admin")

    def service() -> RadioSetupService:
        if context.radio_setup is None:
            raise AuthError("radio_setup_unavailable", 503)
        return context.radio_setup

    @routes.post("/searches", response_model=RadioSearch, openapi_extra=policy("admin"))
    def search(value: SearchInput, _principal: Annotated[Principal, Depends(admin)]) -> RadioSearch:
        """Name the radios that are present. Nothing is opened, and nothing is stored."""
        return service().search(value.transport)

    @routes.post(
        "/checks",
        response_model=RadioCheck,
        status_code=201,
        openapi_extra=mutation_policy("admin"),
    )
    def begin(
        value: RadioAddressInput,
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> RadioCheck:
        """Open the picked radio, and read its name. An unfinished check of the caller ends."""
        address = RadioAddress(value.transport, value.endpoint, value.port, value.baudrate)
        return service().begin(principal, address, idempotency_key(request))

    @routes.get("/checks/{check_id}", response_model=RadioCheck, openapi_extra=policy("admin"))
    def check(check_id: CheckId, _principal: Annotated[Principal, Depends(admin)]) -> RadioCheck:
        return service().check(check_id)

    @routes.put("/checks/{check_id}/code", response_model=RadioCheck, openapi_extra=policy("admin"))
    def enter_code(
        check_id: CheckId,
        value: PairingCodeInput,
        _principal: Annotated[Principal, Depends(admin)],
    ) -> RadioCheck:
        return service().enter_code(check_id, value.code.get_secret_value())

    @routes.delete("/checks/{check_id}", response_model=RadioCheck, openapi_extra=policy("admin"))
    def cancel(check_id: CheckId, principal: Annotated[Principal, Depends(admin)]) -> RadioCheck:
        return service().cancel(principal, check_id)

    @routes.put(
        "/checks/{check_id}/connection",
        response_model=RadioConnection,
        openapi_extra={
            **policy("admin"),
            "x-conditional-permissions": ["radio:command"],
        },
    )
    def connect(
        check_id: CheckId, value: ConnectInput, principal: Annotated[Principal, Depends(admin)]
    ) -> RadioConnection:
        """Save the checked radio, and start to collect. A repeated call finds the same source."""
        return service().connect(principal, check_id, value.name, value.network_id)

    @routes.post(
        "/internet",
        response_model=RadioConnection,
        status_code=201,
        openapi_extra=mutation_policy("admin"),
    )
    def watch(
        value: WatchInput, request: Request, principal: Annotated[Principal, Depends(admin)]
    ) -> RadioConnection:
        """Listen to a server on the internet. BunnyUI sends no mesh packets this way."""
        server, credentials = value.server, None
        if server is not None and server.password is not None and server.username is None:
            raise AuthError("broker_username_required", 422)
        if server is not None and server.username is not None:
            password = server.password.get_secret_value() if server.password else ""
            credentials = (server.username.get_secret_value(), password)
        return service().watch(
            principal,
            value.region,
            value.area,
            (server.hostname, server.port, server.tls) if server is not None else None,
            credentials,
            (value.replaces.source_id, value.replaces.revision) if value.replaces else None,
            value.network_id,
            request_key(principal, request, "radio-setup.internet"),
        )

    return routes
