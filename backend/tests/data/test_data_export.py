"""Exports preserve text and numeric measurements without executable CSV cells."""

import csv
import io
import json

import pytest
from bunnyui.services.data_export import ExportTooLarge, render_metadata_page


@pytest.mark.parametrize("name", ["=SUM(1,2)", "+cmd", "-cmd", "@SUM(1)", " \t=1", " \ufeff=1"])
def test_csv_formula_prefixes_in_names_are_neutralized(name: str) -> None:
    data = render_metadata_page([{"name": name, "snr_db": -3.25}], ("name", "snr_db"), format="csv")
    rows = list(csv.reader(io.StringIO(data.decode())))
    expected = " \t'=1" if name == " \t=1" else "'" + name
    assert rows == [["name", "snr_db"], [expected, "-3.25"]]


def test_server_columns_exclude_extra_payload_and_preserve_quoted_text() -> None:
    name = 'A, "quoted"\nnode'
    row = {"name": name, "raw_payload": "not-for-export", "count": 2}
    data = render_metadata_page([row], ("name", "count"), format="csv")
    assert "not-for-export" not in data.decode()
    assert list(csv.reader(io.StringIO(data.decode())))[1] == [name, "2"]
    ndjson = render_metadata_page([row], ("name", "count"), format="ndjson")
    assert json.loads(ndjson) == {"name": name, "count": 2}


def test_ndjson_text_is_data_and_keeps_missing_measurements_unknown() -> None:
    row = {"name": "=not-a-formula-in-json", "snr_db": None}
    output = render_metadata_page([row], ("name", "snr_db"), format="ndjson")
    assert json.loads(output) == row


def test_export_limits_apply_before_a_response_is_returned() -> None:
    with pytest.raises(ExportTooLarge):
        render_metadata_page([{"id": "x"}] * 501, ("id",), format="ndjson")
    with pytest.raises(ExportTooLarge):
        render_metadata_page([{"name": "x" * (4 * 1024**2)}], ("name",), format="csv")


def test_nonfinite_measurements_and_object_representations_are_rejected() -> None:
    for value in (float("nan"), float("inf"), object()):
        with pytest.raises(ValueError):
            render_metadata_page([{"value": value}], ("value",), format="ndjson")
