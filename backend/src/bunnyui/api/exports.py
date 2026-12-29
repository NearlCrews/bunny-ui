"""Bounded, audited metadata exports using the same supported page services."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal, cast

from bunnyui.api.context import Context, policy
from bunnyui.api.history import service as history_service
from bunnyui.api.history_queries import (
    DETAIL_PARAMETERS,
    SUMMARY_PARAMETERS,
    documented_parameters,
    page_request,
    summary_query,
    workspace_query,
)
from bunnyui.api.workspace_pages import service as page_service
from bunnyui.domain.auth import AuthError, Principal
from bunnyui.domain.history import SummaryPage
from bunnyui.domain.rollups import RollupFamily
from bunnyui.domain.workspace import DetailKind
from bunnyui.services.data_export import render_metadata_page
from fastapi import APIRouter, Depends, Request
from starlette.responses import Response

COLUMNS: dict[DetailKind, tuple[str, ...]] = {
    # Positions are left out, because an export can leave the owner's private network.
    "nodes": ("id", "name", "protocol", "network_id", "source_id", "watched", "last_heard"),
    "traffic": (
        "id",
        "protocol",
        "network_id",
        "sender",
        "destination",
        "packet_id",
        "packet_type",
        "received_at",
        "counts_as_traffic",
        "reception_count",
        "observation_count",
        "excluded_observation_count",
        "provenance",
    ),
    "receptions": (
        "id",
        "source_id",
        "receiver",
        "received_at",
        "connection",
        "ingest_class",
        "decode_state",
        "authenticity",
        "via_mqtt",
        "rssi_dbm",
        "snr_db",
        "evidence",
        "counts_as_traffic",
    ),
    "links": (
        "id",
        "transmitter",
        "receiver",
        "reporter",
        "source_id",
        "evidence",
        "snr_db",
        "observed_at",
        "sample_count",
        "known_signal_samples",
        "provenance",
        "possibly_cached_repeats",
    ),
}
# Without these, a provisional or incomplete total would look like a settled one.
BUCKET_COLUMNS = (
    "bucket_start",
    "bucket_state",
    "bucket_completeness",
    "bucket_current",
    "bucket_late_changes",
)
FORMAT = frozenset({"format"})
DESCRIPTION = (
    "One metadata page of at most 500 rows and 4 MiB. Follow X-Next-Cursor to request "
    "another page. Exports exclude payloads, positions, credentials, and channel keys. "
    "Detail exports accept the workspace filters. A reception export also requires packet. "
    "A summary export accepts family, grain, scope, and that family's dimensions, and it "
    "requires since and until."
)


@dataclass(frozen=True)
class ExportPage:
    columns: tuple[str, ...]
    rows: Sequence[Mapping[str, object]]
    cursor: str
    next_cursor: str | None
    changed_since_start: bool


def _summary_page(context: Context, request: Request, principal: Principal) -> ExportPage:
    try:
        family = RollupFamily(request.query_params.get("family", RollupFamily.PACKETS.value))
    except ValueError as error:
        raise AuthError("invalid_request", 422) from error
    selection = summary_query(request, family, extra_parameters=FORMAT | {"family"})
    page = history_service(context).summaries(principal, selection, page_request(request))
    return ExportPage(
        (*BUCKET_COLUMNS, *page.dimensions, *(measure.name for measure in page.measures)),
        _summary_rows(page),
        page.cursor,
        page.next_cursor,
        page.changed_since_start,
    )


def _summary_rows(page: SummaryPage) -> list[dict[str, object]]:
    buckets = {bucket.since: bucket for bucket in page.buckets}
    rows: list[dict[str, object]] = []
    for item in page.items:
        bucket = buckets[item.bucket_start]
        rows.append(
            {
                "bucket_start": item.bucket_start,
                "bucket_state": bucket.state,
                "bucket_completeness": bucket.completeness,
                "bucket_current": bucket.current,
                "bucket_late_changes": bucket.late_changes,
                **item.dimensions,
                # Bin arrays have an explicit portable JSON representation in one cell.
                **{
                    name: json.dumps(value) if isinstance(value, tuple) else value
                    for name, value in item.measures.items()
                },
            }
        )
    return rows


def _detail_page(
    context: Context, kind: DetailKind, request: Request, principal: Principal
) -> ExportPage:
    subject = None
    extra = FORMAT
    if kind == "receptions":
        # Reception exports address the parent's supported list explicitly.
        extra |= {"packet"}
        subject = request.query_params.get("packet")
        if subject is None:
            raise AuthError("invalid_request", 422)
    query = workspace_query(request, extra_parameters=extra)
    page = page_service(context).details(principal, kind, query, page_request(request), subject)
    columns = COLUMNS[kind]
    return ExportPage(
        columns,
        [{name: getattr(item, name) for name in columns} for item in page.items],
        page.cursor,
        page.next_cursor,
        page.changed_since_start,
    )


def router(context: Context) -> APIRouter:
    routes = APIRouter(prefix="/api/v1")
    admin = context.require("admin")

    @routes.get(
        "/exports/{kind}",
        response_class=Response,
        openapi_extra={
            **policy("admin"),
            "x-required-permissions": ["admin", "observe:read"],
            "description": DESCRIPTION,
            "parameters": documented_parameters(
                DETAIL_PARAMETERS | SUMMARY_PARAMETERS | FORMAT | {"family", "packet"}
            ),
        },
        responses={
            200: {
                "content": {
                    media_type: {"schema": {"type": "string"}}
                    for media_type in ("text/csv", "application/x-ndjson")
                },
                "headers": {
                    name: {"schema": {"type": "string"}, "description": description}
                    for name, description in {
                        "Content-Disposition": "Suggested download filename.",
                        "X-Data-Cursor": "Current data cursor for the response.",
                        "X-Next-Cursor": (
                            "Pass this cursor to retrieve the next page, when present."
                        ),
                        "X-Changed-Since-Start": (
                            "Whether the data changed since paging began, as true or false."
                        ),
                    }.items()
                },
            }
        },
    )
    def export(
        kind: Literal["nodes", "traffic", "receptions", "links", "summary"],
        request: Request,
        principal: Annotated[Principal, Depends(admin)],
    ) -> Response:
        if "observe:read" not in principal.permissions:
            raise AuthError("permission_denied", 403)
        format = request.query_params.get("format", "csv")
        if format not in {"csv", "ndjson"}:
            raise AuthError("invalid_request", 422)
        page = (
            _summary_page(context, request, principal)
            if kind == "summary"
            else _detail_page(context, kind, request, principal)
        )
        document = render_metadata_page(
            page.rows, page.columns, format=cast(Literal["csv", "ndjson"], format)
        )
        # The entry is durable before any data leaves. A failed audit prevents the export.
        history_service(context).record_export(principal, kind, "completed")
        headers = {
            "Content-Disposition": f'attachment; filename="bunny-ui-{kind}.{format}"',
            "X-Data-Cursor": page.cursor,
            "X-Changed-Since-Start": str(page.changed_since_start).lower(),
        }
        if page.next_cursor is not None:
            headers["X-Next-Cursor"] = page.next_cursor
        return Response(
            document,
            media_type="text/csv" if format == "csv" else "application/x-ndjson",
            headers=headers,
        )

    return routes
