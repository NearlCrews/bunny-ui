"""Exports hold fixed metadata columns, stay bounded, and record who received them."""

import csv
import io
import json
from datetime import timedelta
from typing import Any

import pytest
from bunnyui.services import data_export
from bunnyui.storage.ingest_tables import LogicalPacketRow
from bunnyui.storage.rollups import mark_dirty
from bunnyui.storage.source_tables import ChannelRow, NetworkRow, SourceConfigurationRow

from backend.tests.history_api.support import (
    Harness,
    advance_cursor,
    audits,
    expect_problem,
    node_row,
    source_row,
    utc,
)
from backend.tests.retention.support import (
    DAY,
    NETWORK,
    NEXT_DAY,
    NODE,
    RECEIVER,
    SOURCE,
    at,
    compute,
    link,
    packet,
    reception,
    store,
)

pytestmark = pytest.mark.integration
RANGE = {"since": utc(DAY), "until": utc(NEXT_DAY)}
CANARY = "private-canary-value"
FORMULA = '=HYPERLINK("https://foreign.invalid")'
# These literal lists are the public file format. Changing one breaks saved imports.
COLUMNS = {
    "nodes": "id,name,protocol,network_id,source_id,watched,last_heard",
    "traffic": (
        "id,protocol,network_id,sender,destination,packet_id,packet_type,received_at,"
        "counts_as_traffic,reception_count,observation_count,excluded_observation_count,provenance"
    ),
    "receptions": (
        "id,source_id,receiver,received_at,connection,ingest_class,decode_state,authenticity,"
        "via_mqtt,rssi_dbm,snr_db,evidence,counts_as_traffic"
    ),
    "links": (
        "id,transmitter,receiver,reporter,source_id,evidence,snr_db,observed_at,sample_count,"
        "known_signal_samples,provenance,possibly_cached_repeats"
    ),
    "summary": (
        "bucket_start,bucket_state,bucket_completeness,bucket_current,bucket_late_changes,packets"
    ),
}


def table(response: Any) -> list[dict[str, str]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/csv")
    return list(csv.DictReader(io.StringIO(response.text, newline="")))


def lines(response: Any) -> list[dict[str, Any]]:
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/x-ndjson")
    return [json.loads(line) for line in response.text.splitlines()]


def subject(kind: str) -> dict[str, str]:
    return {"packet": "p"} if kind == "receptions" else {}


@pytest.fixture
def evidence(harness: Harness) -> Harness:
    """Store one record of each kind, beside secrets and content that no export may show."""
    database = harness.database
    store(
        database,
        source_row(),
        NetworkRow(id=NETWORK, name="Fictional network", protocol="meshtastic"),
        LogicalPacketRow(id="p", network_id=NETWORK, payload={"text": CANARY}),
    )
    store(
        database,
        node_row(NODE, FORMULA),
        node_row(RECEIVER, "Plain, \u201cquoted\u201d\nname"),
        ChannelRow(
            id="channel",
            network_id=NETWORK,
            name=CANARY,
            mode="aes",
            revision=1,
            secret_key_id="synthetic",
            secret_ciphertext=CANARY.encode(),
        ),
        SourceConfigurationRow(
            id=SOURCE,
            network_id=NETWORK,
            revision=1,
            client_id="fictional-client",
            settings={"name": SOURCE, "enabled": True, "username": CANARY},
            secret_key_id="synthetic",
            secret_ciphertext=CANARY.encode(),
        ),
        packet("p", provenance="+report"),
        reception("counted", "p", at(10), snr_db=-3.25),
        reception("excluded", "p", at(10.5), counts_as_traffic=False),
        link("measured", at(10), snr_db=-3.25),
    )
    compute(database, NEXT_DAY + timedelta(hours=12))
    return harness


def test_columns_are_fixed_and_no_format_contains_content_or_secrets(evidence: Harness) -> None:
    for kind, columns in COLUMNS.items():
        for format in ("csv", "ndjson"):
            params = {**RANGE, **subject(kind), "format": format}
            response = evidence.get(f"/exports/{kind}", **params)
            assert response.status_code == 200, response.text
            assert CANARY not in response.text and CANARY not in str(response.headers)
            name = f'attachment; filename="bunny-ui-{kind}.{format}"'
            assert response.headers["content-disposition"] == name
            assert response.headers["cache-control"] == "no-store"
            assert response.headers["x-changed-since-start"] == "false"
            assert "x-next-cursor" not in response.headers
            if format == "csv":
                assert response.text.split("\r\n", 1)[0] == columns
            else:
                rows = lines(response)
                assert rows and all(",".join(row) == columns for row in rows)


def test_csv_neutralizes_formulas_while_ndjson_keeps_the_stored_text(evidence: Harness) -> None:
    names = {row["id"]: row["name"] for row in table(evidence.get("/exports/nodes", **RANGE))}
    plain = "Plain, \u201cquoted\u201d\nname"
    assert names == {NODE: "'" + FORMULA, RECEIVER: plain}
    raw = lines(evidence.get("/exports/nodes", **RANGE, format="ndjson"))
    assert {row["id"]: row["name"] for row in raw} == {NODE: FORMULA, RECEIVER: plain}

    (packet_row,) = table(evidence.get("/exports/traffic", **RANGE))
    assert packet_row["provenance"] == "'+report"
    assert (packet_row["reception_count"], packet_row["excluded_observation_count"]) == ("1", "1")
    copies = table(evidence.get("/exports/receptions", **RANGE, packet="p"))
    # A negative measurement is a number, not a formula. A missing one stays empty.
    assert [(row["id"], row["snr_db"], row["rssi_dbm"]) for row in copies] == [
        ("counted", "-3.25", ""),
        ("excluded", "", ""),
    ]


def test_an_export_continues_after_500_rows_and_each_page_is_audited(harness: Harness) -> None:
    ids = [f"node-{index:03d}" for index in range(501)]
    store(harness.database, source_row())
    store(harness.database, *(node_row(id) for id in ids))
    expect_problem(harness.get("/exports/nodes", **RANGE, limit=501), 422, "invalid_request")
    assert audits(harness.database, "data.export") == []

    first = harness.get("/exports/nodes", **RANGE, limit=500)
    cursor = first.headers["x-next-cursor"]
    assert first.headers["x-data-cursor"] == harness.read("/snapshot")["cursor"]
    advance_cursor(harness.database)
    second = harness.get("/exports/nodes", **RANGE, limit=500, page_cursor=cursor)
    assert [row["id"] for row in (*table(first), *table(second))] == ids
    assert "x-next-cursor" not in second.headers
    assert second.headers["x-changed-since-start"] == "true"
    # A page and an export of one kind share their cursors, because they share the query.
    page = harness.read("/workspace/nodes", **RANGE, page_cursor=cursor)
    assert [row["id"] for row in page["items"]] == ids[500:]
    entries = audits(harness.database, "data.export")
    assert [(target, result) for _, target, result in entries] == [("nodes", "completed")] * 2


def test_an_oversized_page_is_refused_whole_and_can_continue_with_fewer_rows(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = [f"node-{index:03d}" for index in range(60)]
    store(harness.database, source_row())
    store(harness.database, *(node_row(id) for id in ids))
    first = harness.get("/exports/nodes", **RANGE, limit=10)
    query = {**RANGE, "page_cursor": first.headers["x-next-cursor"]}
    monkeypatch.setattr(data_export, "MAX_EXPORT_BYTES", 2000)
    expect_problem(harness.get("/exports/nodes", **query, limit=50), 413, "export_too_large")
    assert len(audits(harness.database, "data.export")) == 1
    second = harness.get("/exports/nodes", **query, limit=10)
    assert [row["id"] for row in table(second)] == ids[10:20]
    assert len(second.content) <= 2000


def test_summary_rows_state_whether_their_totals_are_settled(evidence: Harness) -> None:
    query = {**RANGE, "family": "signal", "grain": "hourly"}
    (row,) = table(evidence.get("/exports/summary", **query))
    assert (row["bucket_state"], row["bucket_current"]) == ("open", "True")
    bins = json.loads(row["snr_bins"])
    assert len(bins) == 34 and sum(bins) == 1
    # No RSSI value is known. Its count is zero, but its sum is unknown.
    assert (row["snr_sum"], row["rssi_count"], row["rssi_sum"]) == ("-3.25", "0", "")

    with evidence.database.session() as session:
        mark_dirty(session, [at(10)])
    (outdated,) = lines(evidence.get("/exports/summary", **query, format="ndjson"))
    assert outdated["bucket_current"] is False and outdated["bucket_completeness"] == "complete"
    assert outdated["rssi_sum"] is None and outdated["samples"] == 1
    page = evidence.read("/statistics/signal", **RANGE, grain="hourly")
    (item,) = page["items"]
    assert {name: outdated[name] for name in item["dimensions"]} == item["dimensions"]


@pytest.mark.parametrize(
    "kind,params,code",
    [
        ("nodes", {"format": "xlsx"}, "invalid_request"),
        ("nodes", {"format": ["csv", "ndjson"]}, "invalid_request"),
        ("nodes", {"family": "packets"}, "invalid_request"),
        ("traffic", {"packet": "p"}, "invalid_request"),
        # The parent packet is required, because one page lists the copies of one packet.
        ("receptions", {}, "invalid_request"),
        ("summary", {"family": "bogus"}, "invalid_request"),
        ("summary", {"source": SOURCE}, "invalid_request"),
        ("summary", {"network_id": NETWORK}, "statistics_dimension_unavailable"),
        ("links", {"page_cursor": "altered"}, "invalid_page_cursor"),
        ("messages", {}, "invalid_request"),
    ],
)
def test_a_refused_export_has_a_specific_problem_and_no_audit_entry(
    harness: Harness, kind: str, params: dict[str, Any], code: str
) -> None:
    expect_problem(harness.get(f"/exports/{kind}", **RANGE, **params), 422, code)
    assert audits(harness.database, "data.export") == []


def test_an_unknown_packet_has_no_reception_export(harness: Harness) -> None:
    response = harness.get("/exports/receptions", **RANGE, packet="absent")
    expect_problem(response, 404, "not_found")
    assert audits(harness.database, "data.export") == []
