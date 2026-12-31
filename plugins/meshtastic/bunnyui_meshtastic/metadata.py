"""Whitelist protocol metadata while discarding message, admin, and configuration bodies."""

import math
from dataclasses import dataclass
from datetime import UTC, datetime

from bunnyui.domain.ingestion import (
    NeighborEntry,
    NeighborReport,
    NodeClaim,
    PositionSample,
    RouteReport,
    TelemetryValue,
)
from google.protobuf.message import Message

from bunnyui_meshtastic.generated.meshtastic import (
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
    telemetry_pb2,
)

MAX_NEIGHBORS = 64
MAX_ROUTE = 32
MAX_DATA = 1024
# Observed nodes can run any version. NodeInfo and map reports from firmware
# before 2.8 allow 39 bytes, although current devices store at most 24.
MAX_LONG_NAME = 39


class InvalidMetadata(ValueError):
    pass


@dataclass(frozen=True)
class Metadata:
    node_claim: NodeClaim | None = None
    position: PositionSample | None = None
    neighbors: NeighborReport | None = None
    telemetry: tuple[TelemetryValue, ...] = ()
    traceroute: RouteReport | None = None
    is_map_report: bool = False
    notes: tuple[str, ...] = ()


def _text(value: str, limit: int) -> str | None:
    if len(value.encode("utf-8")) > limit or any(
        ord(char) < 32 or ord(char) == 127 for char in value
    ):
        raise InvalidMetadata("invalid_metadata_string")
    return value or None


def _position(
    latitude: int, longitude: int, precision: int, at: int = 0, origin: str = "position_packet"
) -> PositionSample | None:
    lat, lon = latitude * 1e-7, longitude * 1e-7
    if not -90 <= lat <= 90 or not -180 <= lon <= 180 or not 0 <= precision <= 32:
        raise InvalidMetadata("invalid_position")
    if latitude == longitude == 0:
        return None
    return PositionSample(
        lat, lon, precision or None, datetime.fromtimestamp(at, UTC) if at else None, origin
    )


def _route_snr(values: list[int], nodes: list[int], via_mqtt: bool) -> tuple[float | None, ...]:
    if len(values) != len(nodes) + 1:
        return ()
    if any(value < -128 or value > 127 for value in values):
        raise InvalidMetadata("invalid_route_signal")
    return tuple(
        None if value == -128 or (value == 0 and via_mqtt) else value / 4 for value in values
    )


def _route_mqtt(values: list[int], nodes: list[int], via_mqtt: bool) -> tuple[bool, ...]:
    """Mark the hops of a route that went over MQTT, or return nothing if none did.

    A packet from MQTT has no signal, so firmware writes zero for its hop. Zero can also be a
    measured signal, so it only counts on a trip that can have gone over MQTT.
    """
    if not via_mqtt or len(values) != len(nodes) + 1 or 0 not in values:
        return ()
    return tuple(value == 0 for value in values)


# Values are kept in SI or dimensionless fractions, independent of UI preferences.
_METRICS: dict[str, tuple[str, str, float, float]] = {
    "battery_level": ("battery_level", "1", 0.01, 0),
    "voltage": ("voltage", "V", 1, 0),
    "channel_utilization": ("channel_utilization", "1", 0.01, 0),
    "air_util_tx": ("air_util_tx", "1", 0.01, 0),
    "uptime_seconds": ("uptime", "s", 1, 0),
    "temperature": ("temperature", "K", 1, 273.15),
    "relative_humidity": ("relative_humidity", "1", 0.01, 0),
    "barometric_pressure": ("pressure", "Pa", 100, 0),
    "wind_speed": ("wind_speed", "m/s", 1, 0),
    "wind_gust": ("wind_gust", "m/s", 1, 0),
    "distance": ("distance", "m", 0.001, 0),
    "lux": ("illuminance", "lx", 1, 0),
    "ch1_voltage": ("ch1_voltage", "V", 1, 0),
    "ch2_voltage": ("ch2_voltage", "V", 1, 0),
    "ch3_voltage": ("ch3_voltage", "V", 1, 0),
    "ch1_current": ("ch1_current", "A", 0.001, 0),
    "ch2_current": ("ch2_current", "A", 0.001, 0),
    "ch3_current": ("ch3_current", "A", 0.001, 0),
}


# Firmware reports a battery level above 100 percent to say that it runs on external power.
MAX_BATTERY_PERCENT = 100
EXTERNAL_POWER = TelemetryValue("external_power", 1.0, "bool")


def _telemetry(message: Message) -> tuple[TelemetryValue, ...]:
    result: list[TelemetryValue] = []
    for descriptor, value in message.ListFields():
        if descriptor.name == "battery_level" and value > MAX_BATTERY_PERCENT:
            # The charge is unknown here. Neither a full nor an empty battery was reported.
            result.append(EXTERNAL_POWER)
            continue
        definition = _METRICS.get(descriptor.name)
        if definition is None:
            continue
        name, unit, scale, offset = definition
        number = float(value) * scale + offset
        if not math.isfinite(number):
            raise InvalidMetadata("invalid_telemetry_number")
        result.append(TelemetryValue(name, number, unit))
    return tuple(result)


def parse_metadata(data: mesh_pb2.Data, sender: int | None, via_mqtt: bool) -> Metadata:
    if len(data.payload) > MAX_DATA:
        raise InvalidMetadata("payload_too_large")
    if data.portnum == portnums_pb2.NODEINFO_APP:
        if sender is None:
            raise InvalidMetadata("node_claim_sender_absent")
        user = mesh_pb2.User.FromString(data.payload)
        if user.id and user.id.lower() != f"!{sender:08x}":
            raise InvalidMetadata("node_claim_sender_mismatch")
        if len(user.public_key) not in {0, 32}:
            raise InvalidMetadata("invalid_public_key_length")
        return Metadata(
            node_claim=NodeClaim(
                sender or 0,
                _text(user.long_name, MAX_LONG_NAME),
                _text(user.short_name, 4),
                user.public_key or None,
            )
        )
    if data.portnum == portnums_pb2.POSITION_APP:
        sample = mesh_pb2.Position.FromString(data.payload)
        if not sample.HasField("latitude_i") or not sample.HasField("longitude_i"):
            return Metadata(notes=("position_coordinates_absent",))
        return Metadata(
            position=_position(
                sample.latitude_i, sample.longitude_i, sample.precision_bits, sample.timestamp
            )
        )
    if data.portnum == portnums_pb2.MAP_REPORT_APP:
        if sender is None:
            raise InvalidMetadata("map_report_sender_absent")
        report = mqtt_pb2.MapReport.FromString(data.payload)
        claim = NodeClaim(
            sender or 0,
            _text(report.long_name, MAX_LONG_NAME),
            _text(report.short_name, 4),
            firmware=_text(report.firmware_version, 64),
        )
        position = (
            _position(
                report.latitude_i,
                report.longitude_i,
                report.position_precision,
                origin="map_report",
            )
            if report.has_opted_report_location
            else None
        )
        return Metadata(
            node_claim=claim,
            position=position,
            is_map_report=True,
            notes=("map_report_not_traffic",),
        )
    if data.portnum == portnums_pb2.NEIGHBORINFO_APP:
        report = mesh_pb2.NeighborInfo.FromString(data.payload)
        if len(report.neighbors) > MAX_NEIGHBORS:
            raise InvalidMetadata("too_many_neighbors")
        if sender is None or report.node_id != sender:
            raise InvalidMetadata("neighbor_reporter_mismatch")
        entries: list[NeighborEntry] = []
        seen: set[int] = set()
        for neighbor in report.neighbors:
            if neighbor.node_id in {0, 0xFFFFFFFF}:
                continue
            if neighbor.node_id in seen:
                raise InvalidMetadata("duplicate_neighbor")
            seen.add(neighbor.node_id)
            if not math.isfinite(neighbor.snr):
                raise InvalidMetadata("invalid_neighbor_signal")
            entries.append(NeighborEntry(neighbor.node_id, neighbor.snr))
        return Metadata(
            neighbors=NeighborReport(
                report.node_id, tuple(entries), report.node_broadcast_interval_secs or None
            ),
            notes=("neighbor_signal_presence_implicit", "zero_neighbor_requires_rf_evidence"),
        )
    if data.portnum == portnums_pb2.TRACEROUTE_APP:
        report = mesh_pb2.RouteDiscovery.FromString(data.payload)
        if (
            max(
                len(report.route),
                len(report.route_back),
                len(report.snr_towards),
                len(report.snr_back),
            )
            > MAX_ROUTE
        ):
            raise InvalidMetadata("route_too_long")
        forward, reverse = list(report.route), list(report.route_back)
        towards, back = list(report.snr_towards), list(report.snr_back)
        # The packet says how it traveled itself. A reply says nothing about the trip of its
        # request, where a zero is far more often a hop over MQTT than a measured signal.
        out_by_mqtt = via_mqtt or bool(data.request_id)
        return Metadata(
            traceroute=RouteReport(
                tuple(forward),
                _route_snr(towards, forward, out_by_mqtt),
                tuple(reverse),
                _route_snr(back, reverse, via_mqtt),
                data.request_id or None,
                _route_mqtt(towards, forward, out_by_mqtt),
                _route_mqtt(back, reverse, via_mqtt),
            ),
            notes=("route_unknown_relay_sentinel_preserved",),
        )
    if data.portnum == portnums_pb2.TELEMETRY_APP:
        report = telemetry_pb2.Telemetry.FromString(data.payload)
        variant = report.WhichOneof("variant")
        if variant in {"device_metrics", "environment_metrics", "power_metrics"}:
            values = _telemetry(getattr(report, variant))
            return Metadata(telemetry=values)
    return Metadata()
