"""Exported text starts no formula at the separators that spreadsheets commonly use.

These cases cover comma, semicolon, tab, and line separators. They do not describe every
import setting of every spreadsheet.
"""

import csv
import io
import json
from typing import Literal

import pytest
from bunnyui.services import data_export
from bunnyui.services.data_export import ExportTooLarge, render_metadata_page

SNR = -3.25
FORMULAS = (
    "x;=1+1;y",
    "x\n=1+1",
    "x\r=1+1",
    "x\r\n=1+1",
    "x\t@SUM(1)",
    "x,=1+1",
    "x; \ufeff=1",
    "\ufeff;\u00a0+1",
    "x;\t-1",
    "x;;=1",
    ";=1",
    "=1;+2",
    " \t=1",
    # Another separator exposes the quotes that this file adds around a cell.
    'x;"=1+1";y',
    'a";=1',
    '"=1',
)


def render(name: str, columns: tuple[str, ...], format: Literal["csv", "ndjson"] = "csv") -> str:
    row = {"id": "node", "name": name, "snr_db": SNR}
    return render_metadata_page([row], columns, format=format).decode()


def cells(document: str, delimiter: str) -> list[str]:
    rows = csv.reader(io.StringIO(document, newline=""), delimiter=delimiter)
    return [cell for row in rows for cell in row]


@pytest.mark.parametrize("columns", [("id", "name", "snr_db"), ("name", "id", "snr_db")])
@pytest.mark.parametrize("name", FORMULAS)
def test_no_separator_exposes_a_formula(name: str, columns: tuple[str, ...]) -> None:
    document = render(name, columns)
    for delimiter in ",;\t":
        for cell in cells(document, delimiter):
            start = cell.lstrip(" \t\r\n\u00a0\ufeff")
            # The measurement is the only number in this file.
            assert cell == str(SNR) or not start.startswith(("=", "+", "-", "@")), delimiter


@pytest.mark.parametrize("name", FORMULAS)
def test_the_documented_format_changes_only_by_visible_apostrophes(name: str) -> None:
    header, row = csv.reader(io.StringIO(render(name, ("id", "name", "snr_db")), newline=""))
    assert header == ["id", "name", "snr_db"]
    assert (row[0], row[2]) == ("node", "-3.25")
    assert row[1] != name and row[1].replace("'", "") == name
    # JSON has no cells, so its text stays exactly as stored.
    stored = json.loads(render(name, ("id", "name", "snr_db"), "ndjson"))
    assert stored == {"id": "node", "name": name, "snr_db": SNR}


def test_an_apostrophe_precedes_only_the_part_that_could_be_a_formula() -> None:
    row = cells(render("x;=1+1;y", ("name",)), ",")
    assert row == ["name", "x;'=1+1;y"]


@pytest.mark.parametrize(
    "name", ["Ridge; north", "Smith, Ann", "a-b=c", "x;y=1", "signal -3 dB", "1;2\n3", '"North"']
)
def test_ordinary_punctuation_is_unchanged(name: str) -> None:
    assert cells(render(name, ("name",)), ",") == ["name", name]


def test_the_byte_limit_includes_added_apostrophes(monkeypatch: pytest.MonkeyPatch) -> None:
    plain = render(";x1" * 100, ("name",))
    monkeypatch.setattr(data_export, "MAX_EXPORT_BYTES", len(plain.encode()))
    assert render(";x1" * 100, ("name",)) == plain
    # This text has the same length until its 100 apostrophes are added.
    with pytest.raises(ExportTooLarge):
        render(";=1" * 100, ("name",))


def test_long_untrusted_padding_takes_time_only_for_its_length() -> None:
    # An expression that searched again from each position would not finish here.
    padding = " " * 1_000_000
    assert render(padding + "x", ("name",)) == f"name\r\n{padding}x\r\n"
    separated = "\t " * 500_000
    assert render(separated + "=1", ("name",)).endswith("\t \t' =1\r\n")
