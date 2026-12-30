"""Validate public history selectors without allowing silent, unsupported filters."""

from collections.abc import Iterable
from datetime import UTC, datetime

from bunnyui.domain.auth import AuthError
from bunnyui.domain.pages import MAX_PAGE_SIZE, MAX_PAGE_TOKEN, PageRequest
from bunnyui.domain.rollups import (
    FAMILIES,
    Grain,
    RollupFamily,
    RollupSelection,
    UnsupportedRollupFilter,
)
from bunnyui.domain.workspace import (
    CONNECTION_TYPES,
    DEFAULT_RANGE,
    EVIDENCE_TYPES,
    TimeRange,
    WorkspaceFilters,
    WorkspaceQuery,
)
from fastapi import Request
from pydantic import AwareDatetime, TypeAdapter

DEFAULT_PAGE_SIZE = 100
MAX_SUMMARY_BUCKETS = 2400
MAX_SELECTOR_LENGTH = 120
PAGE_PARAMETERS = frozenset({"limit", "page_cursor"})
FILTER_PARAMETERS = (
    "protocol",
    "network",
    "source",
    "connection",
    "evidence",
    "search",
    "node",
)
DETAIL_PARAMETERS = PAGE_PARAMETERS | {*FILTER_PARAMETERS, "watched", "since", "until"}
SUMMARY_CONTROLS = PAGE_PARAMETERS | {"grain", "since", "until", "scope"}
SUMMARY_PARAMETERS = SUMMARY_CONTROLS | {
    name
    for definition in FAMILIES.values()
    for dimensions in definition.scopes.values()
    for name in dimensions
}

_TIMESTAMP: TypeAdapter[datetime] = TypeAdapter(AwareDatetime)
_FILTERS = TypeAdapter(WorkspaceFilters)
_SCHEMAS: dict[str, dict[str, object]] = {
    "limit": {
        "type": "integer",
        "minimum": 1,
        "maximum": MAX_PAGE_SIZE,
        "default": DEFAULT_PAGE_SIZE,
    },
    "page_cursor": {"type": "string", "maxLength": MAX_PAGE_TOKEN},
    "since": {"type": "string", "format": "date-time"},
    "until": {"type": "string", "format": "date-time"},
    "watched": {"type": "boolean"},
    "protocol": {"type": "string", "enum": ["meshtastic", "meshcore"]},
    # A summary keeps the label that was observed, so only detail filters are closed lists.
    "connection": {"type": "string", "examples": list(CONNECTION_TYPES)},
    "evidence": {"type": "string", "examples": list(EVIDENCE_TYPES)},
    "grain": {"type": "string", "enum": [grain.value for grain in Grain], "default": "daily"},
    "scope": {
        "type": "string",
        "enum": sorted(
            {scope for item in FAMILIES.values() for scope in item.scopes if scope is not None}
        ),
    },
    "family": {
        "type": "string",
        "enum": [family.value for family in RollupFamily],
        "default": RollupFamily.PACKETS.value,
    },
    "format": {"type": "string", "enum": ["csv", "ndjson"], "default": "csv"},
    "baseline_since": {"type": "string", "format": "date-time"},
    "baseline_until": {"type": "string", "format": "date-time"},
    "cycle": {"type": "string", "enum": ["day", "week"], "default": "day"},
    "time_zone": {"type": "string", "maxLength": MAX_SELECTOR_LENGTH, "default": "UTC"},
}


def documented_parameters(
    names: Iterable[str], *, required: frozenset[str] = frozenset()
) -> list[dict[str, object]]:
    """Describe hand-validated query parameters in the same terms for every history route."""
    return [
        {
            "name": name,
            "in": "query",
            "required": name in required,
            "schema": _SCHEMAS.get(name, {"type": "string", "maxLength": MAX_SELECTOR_LENGTH}),
        }
        for name in sorted(names)
    ]


def parameters(request: Request, allowed: frozenset[str]) -> None:
    if set(request.query_params) - allowed or any(
        len(request.query_params.getlist(key)) != 1 for key in request.query_params
    ):
        raise AuthError("invalid_request", 422)


def timestamp(value: str) -> datetime:
    try:
        return _TIMESTAMP.validate_python(value).astimezone(UTC)
    except (ValueError, OverflowError) as error:
        # A valid local time near the first or last year can have no UTC equivalent.
        raise AuthError("invalid_time_range", 422) from error


def page_request(request: Request, *, default: int = DEFAULT_PAGE_SIZE) -> PageRequest:
    limit = request.query_params.get("limit", str(default))
    if (
        not (limit.isascii() and limit.isdecimal())
        or len(limit) > len(str(MAX_PAGE_SIZE))
        or not 1 <= int(limit) <= MAX_PAGE_SIZE
    ):
        raise AuthError("invalid_request", 422)
    # An unusable cursor raises InvalidPageToken, which has its own problem response.
    return PageRequest(int(limit), request.query_params.get("page_cursor"))


def workspace_query(
    request: Request, *, extra_parameters: frozenset[str] = frozenset()
) -> WorkspaceQuery:
    parameters(request, DETAIL_PARAMETERS | extra_parameters)
    values = request.query_params
    if ("since" in values) != ("until" in values):
        raise AuthError("invalid_time_range", 422)
    period = (
        TimeRange(timestamp(values["since"]), timestamp(values["until"]))
        if "since" in values
        else DEFAULT_RANGE
    )
    try:
        WorkspaceQuery(range=period)
    except ValueError as error:
        raise AuthError("invalid_time_range", 422) from error
    watched = None
    if "watched" in values:
        if values["watched"] not in {"true", "false"}:
            raise AuthError("invalid_request", 422)
        watched = values["watched"] == "true"
    try:
        filters = _FILTERS.validate_python(
            {name: values[name] for name in FILTER_PARAMETERS if name in values}
            | {"watched": watched}
        )
        return WorkspaceQuery(filters, period, use_default_range="since" not in values)
    except ValueError as error:
        raise AuthError("invalid_workspace_filter", 422) from error


def summary_query(
    request: Request, family: RollupFamily, *, extra_parameters: frozenset[str] = frozenset()
) -> RollupSelection:
    parameters(request, SUMMARY_PARAMETERS | extra_parameters)
    values = request.query_params
    filters = tuple(
        sorted(
            (name, value)
            for name, value in values.items()
            if name not in SUMMARY_CONTROLS | extra_parameters
        )
    )
    if any("\x00" in value or len(value) > MAX_SELECTOR_LENGTH for _, value in filters):
        # Stored dimensions cannot hold these values, and PostgreSQL rejects the first kind.
        raise AuthError("invalid_request", 422)
    if "since" not in values or "until" not in values:
        raise AuthError("invalid_statistics_range", 422)
    since, until = timestamp(values["since"]), timestamp(values["until"])
    try:
        selection = RollupSelection(
            family,
            Grain(values.get("grain", Grain.DAILY.value)),
            since,
            until,
            values.get("scope", "all" if FAMILIES[family].scoped else None),
            filters,
        )
    except UnsupportedRollupFilter:
        raise
    except ValueError as error:
        raise AuthError("invalid_statistics_range", 422) from error
    if (selection.until - selection.since) // selection.grain.length > MAX_SUMMARY_BUCKETS:
        raise AuthError("invalid_statistics_range", 422)
    return selection
