"""The permanent fixture submission must equal the payload that older releases stored."""

from dataclasses import replace

from bunnyui.storage.observations import decode_fixture, encode_fixture
from bunnyui_fixture import fixture_batch


def test_unset_report_interval_does_not_change_the_permanent_fixture_payload() -> None:
    batch = fixture_batch()
    payload = encode_fixture(batch)
    # Every start submits this payload again under one key. Another field would make
    # an existing installation reject its own fixture as an idempotency conflict.
    assert {frozenset(link) for link in payload["replay"]["links"]} == {
        frozenset(
            {
                "id",
                "transmitter",
                "receiver",
                "reporter",
                "source_id",
                "evidence",
                "snr_db",
                "observed_at",
                "provenance",
                "connection",
                "delivery_source_ids",
                "delivery_pairs",
            }
        )
    }
    assert {frozenset(source) for source in payload["sources"]} == {
        frozenset({"id", "name", "protocol", "state", "capabilities"})
    }
    assert decode_fixture(payload) == batch


def test_declared_report_interval_survives_fixture_encoding() -> None:
    batch = fixture_batch()
    assert batch.replay is not None
    first, *others = batch.replay.links
    declared = replace(first, report_interval_seconds=14400)
    batch = replace(batch, replay=replace(batch.replay, links=(declared, *others)))
    assert decode_fixture(encode_fixture(batch)) == batch
