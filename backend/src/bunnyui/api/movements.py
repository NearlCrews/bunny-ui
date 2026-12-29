"""The notable packets of the last minutes, for the packet view of the map."""

from typing import Annotated

from bunnyui.api.context import Context, policy
from bunnyui.api.history_queries import documented_parameters, parameters, timestamp
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.movements import MovementPage
from fastapi import APIRouter, Depends, Request

PARAMETERS = frozenset({"after"})


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1/workspace")
    observe = context.require("observe:read")

    @routes.get(
        "/movements",
        response_model=MovementPage,
        openapi_extra={
            **policy("observe:read"),
            "parameters": documented_parameters(PARAMETERS),
        },
    )
    def movements(
        request: Request, principal: Annotated[Principal, Depends(observe)]
    ) -> MovementPage:
        parameters(request, PARAMETERS)
        if context.movements is None:
            raise AuthError("history_service_unavailable", 503)
        after = request.query_params.get("after")
        return context.movements.movements(principal, timestamp(after) if after else None)

    return routes
