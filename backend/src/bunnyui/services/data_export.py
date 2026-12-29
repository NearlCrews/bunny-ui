"""Render one bounded metadata page without spreadsheet formulas or custom objects."""

import csv
import io
import json
import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from math import isfinite
from typing import Literal

from bunnyui.domain.observations import require_utc

MAX_EXPORT_ROWS = 500
MAX_EXPORT_BYTES = 4 * 1024**2
# Text between the separators that spreadsheets commonly split at, whatever this file uses.
_SEGMENT = re.compile(r"[^;,\t\r\n]+")
# Importers can drop leading space, a byte order mark, or a quote before they read a formula.
# Segments never overlap and this never backtracks, so the time grows only with the length.
_FORMULA = re.compile(r'[\s\ufeff"]*+[=+\-@]')


class ExportTooLarge(ValueError):
    """Narrow the selection or reduce the page size before exporting it."""


def _scalar(value: object) -> str | int | float | bool | None:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float) and isfinite(value):
        return value
    if isinstance(value, datetime):
        require_utc(value)
        return value.isoformat()
    raise ValueError("metadata export contains an unsupported value")


def _as_text(segment: re.Match[str]) -> str:
    text = segment[0]
    return "'" + text if _FORMULA.match(text) else text


def _csv_cell(value: str | int | float | bool | None) -> str | int | float | bool | None:
    """Keep text from starting a formula, also where another separator would split it.

    Quoting cannot do this alone. An importer that splits at a semicolon or a tab finds
    this file's quotes inside its cells. A measurement is a number and stays unchanged.
    """
    return _SEGMENT.sub(_as_text, value) if isinstance(value, str) else value


def render_metadata_page(
    rows: Sequence[Mapping[str, object]],
    columns: tuple[str, ...],
    *,
    format: Literal["csv", "ndjson"],
) -> bytes:
    """Select only server-defined columns; no raw payload or object repr is emitted."""
    if len(rows) > MAX_EXPORT_ROWS:
        raise ExportTooLarge("metadata export exceeds its row limit")
    if not columns or len(columns) != len(set(columns)) or len(columns) > 64:
        raise ValueError("export columns must be a distinct server-defined selection")
    if format not in {"csv", "ndjson"}:
        raise ValueError("unsupported metadata export format")
    document = io.StringIO(newline="")
    writer = csv.writer(document, lineterminator="\r\n") if format == "csv" else None
    if writer is not None:
        writer.writerow(columns)
    size = len(document.getvalue().encode())
    for row in rows:
        start = document.tell()
        selected = {name: _scalar(row.get(name)) for name in columns}
        if writer is not None:
            writer.writerow([_csv_cell(selected[name]) for name in columns])
        else:
            document.write(json.dumps(selected, ensure_ascii=False, allow_nan=False) + "\n")
        # Byte limits apply to the complete encoded document, including quoted cells.
        # Pages have at most 500 rows; checking growth here also bounds partial work.
        end = document.tell()
        document.seek(start)
        emitted = document.read()
        document.seek(end)
        size += len(emitted.encode())
        if size > MAX_EXPORT_BYTES:
            raise ExportTooLarge("metadata export exceeds its byte limit")
    result = document.getvalue().encode()
    if len(result) > MAX_EXPORT_BYTES:
        raise ExportTooLarge("metadata export exceeds its byte limit")
    return result
