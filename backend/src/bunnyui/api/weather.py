"""Weather sites and their settings. The provider receives only what is stored here."""

from typing import Annotated

from bunnyui.api.context import Context, idempotency_key, mutation_policy, policy
from bunnyui.api.schemas import Input
from bunnyui.api.virtual_nodes import Revision
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.weather import MAX_SITE_NAME, WeatherState
from bunnyui.domain.weather_towns import MAX_TOWN_WORDS, MIN_TOWN_WORDS, TownMatches
from bunnyui.services.weather import READ, WeatherService, require_weather_read
from fastapi import APIRouter, Depends, Request
from pydantic import Field

type SiteName = Annotated[str, Field(min_length=1, max_length=MAX_SITE_NAME)]


class WeatherInput(Input):
    revision: Revision
    enabled: bool


class SiteInput(Input):
    name: SiteName
    # Rounded to one decimal place, about 11 km, before anything stores or sends it.
    latitude: Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
    longitude: Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class TownInput(Input):
    # What a person typed. It is in the body, because an address can end in a log.
    words: Annotated[str, Field(min_length=MIN_TOWN_WORDS, max_length=MAX_TOWN_WORDS)]


class SiteNameInput(Input):
    name: SiteName
    revision: Revision


def service(context: Context) -> WeatherService:
    if context.weather is None:
        raise AuthError("analysis_unavailable", 503)
    return context.weather


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/weather")
    admin = Depends(context.require("admin"))
    changes = mutation_policy("admin")

    @routes.get(
        "",
        response_model=WeatherState,
        openapi_extra={
            **policy("authenticated"),
            "x-permission-alternatives": [["admin"], list(READ)],
        },
    )
    def state(
        principal: Annotated[Principal, Depends(context.principal)],
    ) -> WeatherState:
        require_weather_read(principal)
        return service(context).state(principal)

    @routes.put("/settings", response_model=WeatherState, openapi_extra=changes)
    def save(
        value: WeatherInput, request: Request, principal: Annotated[Principal, admin]
    ) -> WeatherState:
        return service(context).save(
            principal, value.revision, value.enabled, idempotency_key(request)
        )

    @routes.post("/sites", response_model=WeatherState, status_code=201, openapi_extra=changes)
    def add(
        value: SiteInput, request: Request, principal: Annotated[Principal, admin]
    ) -> WeatherState:
        return service(context).add_site(
            principal, value.name, value.latitude, value.longitude, idempotency_key(request)
        )

    @routes.post("/town-searches", response_model=TownMatches, openapi_extra=policy("admin"))
    def find_towns(value: TownInput, principal: Annotated[Principal, admin]) -> TownMatches:
        """Send these words to Open-Meteo once, and return the towns. Nothing is stored."""
        return service(context).find_towns(principal, value.words)

    @routes.put("/sites/{site_id}", response_model=WeatherState, openapi_extra=changes)
    def rename(
        site_id: str,
        value: SiteNameInput,
        request: Request,
        principal: Annotated[Principal, admin],
    ) -> WeatherState:
        return service(context).rename_site(
            principal, site_id, value.name, value.revision, idempotency_key(request)
        )

    @routes.delete("/sites/{site_id}", response_model=WeatherState, openapi_extra=changes)
    def delete(
        site_id: str, request: Request, principal: Annotated[Principal, admin]
    ) -> WeatherState:
        return service(context).delete_site(principal, site_id, idempotency_key(request))

    return routes
