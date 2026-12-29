"""Metadata limits shared by direct radios and MQTT map reports."""

from datetime import UTC, datetime

import pytest
from bunnyui.domain.ingestion import DecodeResult, metric_state_key
from bunnyui_meshtastic.codec import decode_packet
from bunnyui_meshtastic.generated.meshtastic import (
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
    telemetry_pb2,
)

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
REPORTER = 0x12345678


def map_report(long_name: str) -> DecodeResult:
    packet = mesh_pb2.MeshPacket(id=7, to=0xFFFFFFFF, rx_time=int(NOW.timestamp()))
    setattr(packet, "from", REPORTER)
    packet.decoded.portnum = portnums_pb2.MAP_REPORT_APP
    packet.decoded.payload = mqtt_pb2.MapReport(
        long_name=long_name,
        short_name="MAP",
        firmware_version="2.5.0.synthetic",
        latitude_i=420000000,
        longitude_i=-830000000,
        position_precision=14,
        has_opted_report_location=True,
    ).SerializeToString()
    return decode_packet(packet, NOW, receiver_id=REPORTER, channel=None, map_topic=True)


# Firmware 2.5 declares a 40-byte buffer, which holds 39 bytes and a terminator.
@pytest.mark.parametrize("name", ["N" * 25, "N" * 39, "É" * 19 + "N"])
def test_legacy_map_report_long_name_keeps_its_claim_and_position(name: str) -> None:
    result = map_report(name)
    value = result.observation
    assert result.reason is None and value is not None
    assert value.is_map_report and value.ingest_class == "map_report"
    assert value.node_claim is not None and value.node_claim.name == name
    assert value.position is not None and value.position.origin == "map_report"


@pytest.mark.parametrize("name", ["N" * 40, "É" * 20, "Unsafe\x1bname"])
def test_oversize_or_unsafe_map_report_name_is_still_rejected(name: str) -> None:
    result = map_report(name)
    assert result.observation is None and result.reason == "map_topic_payload_mismatch"


@pytest.mark.parametrize(
    "level,expected",
    [
        (0, ("battery_level", 0.0, "1")),
        (55, ("battery_level", 0.55, "1")),
        (100, ("battery_level", 1.0, "1")),
        (101, ("external_power", 1.0, "bool")),
        (255, ("external_power", 1.0, "bool")),
    ],
)
def test_battery_above_full_reports_external_power_without_inventing_a_charge(
    level: int, expected: tuple[str, float, str]
) -> None:
    packet = mesh_pb2.MeshPacket(id=7, to=0xFFFFFFFF, rx_time=int(NOW.timestamp()))
    setattr(packet, "from", REPORTER)
    packet.decoded.portnum = portnums_pb2.TELEMETRY_APP
    packet.decoded.payload = telemetry_pb2.Telemetry(
        device_metrics=telemetry_pb2.DeviceMetrics(battery_level=level, channel_utilization=25)
    ).SerializeToString()
    result = decode_packet(packet, NOW, receiver_id=REPORTER, channel=None, decoded_by_radio=True)
    assert result.reason is None and result.observation is not None
    # Exactly one of the two metrics appears, and the other telemetry keeps its ratio.
    assert [
        (metric.name, round(metric.value, 6), metric.unit)
        for metric in result.observation.telemetry
    ] == [expected, ("channel_utilization", 0.25, "1")]


def test_only_the_alternative_power_metrics_share_a_state() -> None:
    assert metric_state_key("battery_level") == metric_state_key("external_power") == "power_state"
    for name in ("voltage", "channel_utilization", "ch1_voltage", "temperature"):
        assert metric_state_key(name) == name
