"""The stored health of a source comes back with the types of its contract."""

import json
import warnings
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.sources import HEALTH_TIMES, HEALTH_TUPLES, SourceHealth
from bunnyui.storage.source_tables import SourceHealthRow
from bunnyui.storage.sources import health_view
from pydantic import TypeAdapter

AT = datetime(2026, 12, 27, 12, tzinfo=UTC)


def test_every_time_and_every_list_of_a_stored_health_keeps_its_type() -> None:
    values: dict[str, Any] = {name: AT for name in HEALTH_TIMES}
    values |= {name: (0, 3) for name in HEALTH_TUPLES}
    health = SourceHealth(state="connected", radio_channel_utilization=12.5, **values)
    payload = json.loads(json.dumps(asdict(health), default=datetime.isoformat))
    read = health_view(
        SourceHealthRow(id="source-1", generation=1, payload=payload, occurred_at=AT)
    )
    assert read == health
    with warnings.catch_warnings():
        # Pydantic only warns about a value of another type, and then writes it as it is.
        warnings.simplefilter("error")
        TypeAdapter(SourceHealth).dump_json(read)


def test_the_times_and_lists_come_from_the_contract() -> None:
    assert {"last_received_at", "radio_channel_utilization_at"} <= set(HEALTH_TIMES)
    assert set(HEALTH_TUPLES) == {
        "radio_channel_indices",
        "mqtt_uplink_channels",
        "mqtt_command_channels",
    }
