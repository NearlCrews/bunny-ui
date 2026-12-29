"""MeshCore source validation, exact identities, and truthful capabilities."""

from dataclasses import asdict, astuple, fields
from typing import Any
from unittest.mock import patch

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSource
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.sources import SourceError, SourceHealth

KEY = "a1" * 32


def settings(**changes: Any) -> MeshCoreSettings:
    values: dict[str, Any] = {
        "name": "Fictional companion",
        "network_id": "fictional-network",
        "source_type": "companion",
        "transport": "tcp",
        "endpoint": "gateway.invalid",
        "expected_public_key": KEY,
        **changes,
    }
    return MeshCoreSettings(**values)


def rejection(**changes: Any) -> str:
    with pytest.raises(SourceError) as raised:
        settings(**changes)
    assert raised.value.status == 422
    return raised.value.code


def test_defaults_and_full_canonical_identity() -> None:
    value = settings(expected_public_key=KEY.upper())
    assert value.expected_public_key == KEY
    assert value.expected_node_id == "meshcore:" + KEY
    assert (value.port, value.baudrate, value.enabled) == (5000, 115200, False)
    assert value.ingress_per_second == 100
    assert (value.operation_timeout_seconds, value.handshake_timeout_seconds) == (15, 90)
    # Saved settings hold only configured fields, and load back unchanged.
    assert "expected_node_id" not in asdict(value) and "capabilities" not in asdict(value)
    assert MeshCoreSettings(**asdict(value)) == value


@pytest.mark.parametrize(
    "key",
    ["", "a1" * 31, "a1" * 33, "0" * 64, "g1" * 32, "!11223344", KEY + "\n", " " + KEY[1:]],
)
def test_partial_zero_or_malformed_keys_are_rejected(key: str) -> None:
    assert rejection(expected_public_key=key) == "invalid_meshcore_public_key"


def test_network_length_preserves_the_full_canonical_key() -> None:
    assert settings(network_id="n" * 46).network_id == "n" * 46
    assert rejection(network_id="n" * 47) == "meshcore_network_id_limit"


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"name": " "}, "invalid_source_name"),
        ({"name": "Fictional\x01"}, "invalid_source_name"),
        ({"name": "Fictional\x00"}, "invalid_source_name"),
        ({"name": "Fictional\x7f"}, "invalid_source_name"),
        ({"name": "Fictional\x85"}, "invalid_source_name"),
        ({"name": "Fictional\u2028"}, "invalid_source_name"),
        ({"name": "Fictional\ud800"}, "invalid_source_name"),
        # The stored name keeps its padding, so padding counts toward the limit.
        ({"name": "a" * 121}, "invalid_source_name"),
        ({"name": " " * 5000 + "a"}, "invalid_source_name"),
        ({"name": "a" + " " * 120}, "invalid_source_name"),
        ({"network_id": "not a network"}, "invalid_identifier"),
        ({"source_type": "room_server"}, "invalid_meshcore_source_type"),
        ({"transport": "udp"}, "invalid_transport"),
        ({"endpoint": "two words"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/../etc/fictional"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev//fictional"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional/"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/."}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/./fictional"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/serial/.."}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional\x00"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional\x1b"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional\x7f"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional\x9f"}, "invalid_radio_endpoint"),
        ({"transport": "serial", "endpoint": "/dev/fictional\udcff"}, "invalid_radio_endpoint"),
        # An IPv6 zone is free text, so only the shared check can refuse its controls.
        ({"endpoint": "fe80::1%fictional\x00"}, "invalid_radio_endpoint"),
        ({"transport": "ble", "endpoint": "gateway.invalid"}, "invalid_radio_endpoint"),
        ({"port": 0}, "invalid_radio_endpoint"),
        ({"port": True}, "invalid_radio_endpoint"),
        ({"baudrate": 12345}, "invalid_radio_endpoint"),
        ({"baudrate": True}, "invalid_radio_endpoint"),
        ({"ingress_per_second": 1001}, "invalid_ingress_limit"),
        ({"ingress_per_second": True}, "invalid_ingress_limit"),
        ({"operation_timeout_seconds": float("nan")}, "invalid_radio_timeout"),
        ({"operation_timeout_seconds": 1}, "invalid_radio_timeout"),
        ({"operation_timeout_seconds": True}, "invalid_radio_timeout"),
        ({"handshake_timeout_seconds": 301}, "invalid_radio_timeout"),
        ({"handshake_timeout_seconds": True}, "invalid_radio_timeout"),
        (
            {"operation_timeout_seconds": 60, "handshake_timeout_seconds": 15},
            "invalid_radio_timeout",
        ),
    ],
)
def test_connection_bounds_match_direct_radio_sources(changes: dict[str, Any], code: str) -> None:
    assert rejection(**changes) == code
    shared = {field.name for field in fields(DirectSettings)}
    if set(changes) <= shared:
        base: dict[str, Any] = {
            name: value for name, value in asdict(settings()).items() if name in shared
        }
        values: dict[str, Any] = {**base, "expected_node_id": "!11223344", **changes}
        with pytest.raises(SourceError) as direct:
            DirectSettings(**values)
        assert direct.value.code == code


@pytest.mark.parametrize(
    ("transport", "endpoint"),
    [
        ("serial", "/dev/serial/by-id/fictional-radio"),
        ("serial", "/dev/serial/by-id/usb-Fictional_Radio_00:01-if00-port0"),
        ("serial", "/dev/example-meshtastic"),
        ("serial", "/dev/fictional..radio"),
        ("ble", "aa:BB:cc:DD:ee:01"),
        ("tcp", "2001:db8::1"),
        ("tcp", "Gateway.invalid"),
    ],
)
def test_both_protocols_accept_the_same_limits_without_rewriting_the_endpoint(
    transport: RadioTransport, endpoint: str
) -> None:
    connection: dict[str, Any] = {
        "transport": transport,
        "endpoint": endpoint,
        "port": 65535,
        "baudrate": 9600,
        "ingress_per_second": 1000,
        "operation_timeout_seconds": 60,
        "handshake_timeout_seconds": 300,
    }
    direct = DirectSettings(
        name="Fictional radio",
        network_id="fictional-network",
        expected_node_id="!11223344",
        **connection,
    )
    for value in (settings(**connection), direct):
        assert connection.items() <= asdict(value).items()


@pytest.mark.parametrize("name", ["a", "a" * 120, " Padded ", "Émetteur 1", "Rover 👩\u200d🚀"])
def test_printable_names_are_kept_exactly_as_entered(name: str) -> None:
    assert settings(name=name).name == name
    direct = DirectSettings(name, "fictional", "tcp", "gateway.invalid", "!11223344")
    assert direct.name == name


def test_integer_and_fractional_timeouts_are_both_valid() -> None:
    for operation, handshake in ((2, 15), (2.5, 15.5), (60, 300)):
        value = settings(operation_timeout_seconds=operation, handshake_timeout_seconds=handshake)
        assert (value.operation_timeout_seconds, value.handshake_timeout_seconds) == (
            operation,
            handshake,
        )


def test_direct_settings_keep_their_positional_shape_and_defaults() -> None:
    required = ("Fictional", "fictional", "tcp", "gateway.invalid", "!aabbccdd")
    value = DirectSettings("Fictional", "fictional", "tcp", "gateway.invalid", "!AABBCCDD")
    assert astuple(value) == (
        *required,
        4403,
        115200,
        False,
        100,
        15,
        90,
        False,
        False,
        "",
        False,
    )
    value = DirectSettings(
        "Fictional", "fictional", "tcp", "gateway.invalid", "!AABBCCDD", 4404, 9600, True, 7, 3, 16
    )
    assert astuple(value) == (*required, 4404, 9600, True, 7, 3, 16, False, False, "", False)


def test_each_protocol_reports_its_own_identity_error_in_the_established_order() -> None:
    assert rejection(expected_public_key="", ingress_per_second=0) == "invalid_ingress_limit"
    assert rejection(expected_public_key="", source_type="room") == "invalid_meshcore_public_key"
    for network_id, code in (
        ("fictional", "invalid_native_node"),
        ("not a network", "invalid_identifier"),
    ):
        with pytest.raises(SourceError) as raised:
            DirectSettings("Fictional", network_id, "tcp", "two words", "!00000000")
        assert raised.value.code == code


def test_meshcore_validation_never_creates_a_meshtastic_source() -> None:
    with patch.object(DirectSettings, "__post_init__", side_effect=AssertionError):
        assert settings().expected_node_id == "meshcore:" + KEY
        assert rejection(endpoint="two words") == "invalid_radio_endpoint"


@pytest.mark.parametrize("source_type", ["repeater_log", "repeater_status"])
def test_repeaters_accept_only_a_serial_or_tcp_console(source_type: str) -> None:
    assert settings(source_type=source_type).transport == "tcp"
    serial = settings(source_type=source_type, transport="serial", endpoint="/dev/fictional")
    assert serial.transport == "serial"
    assert (
        rejection(source_type=source_type, transport="ble", endpoint="AA:BB:CC:DD:EE:01")
        == "meshcore_repeater_bluetooth_unsupported"
    )


def test_capabilities_describe_the_selected_mode_only() -> None:
    companion = settings(transport="ble", endpoint="AA:BB:CC:DD:EE:01")
    log, status = settings(source_type="repeater_log"), settings(source_type="repeater_status")
    assert companion.capabilities == ("observe", "traffic", "signal", "contacts")
    # A raw log line has no signal values, and a stock repeater has no packet stream.
    assert log.capabilities == ("observe", "traffic", "local_status")
    assert status.capabilities == ("observe", "local_status")
    assert companion.observes_traffic and log.observes_traffic and not status.observes_traffic


@pytest.mark.parametrize("source_type", ["companion", "repeater_log", "repeater_status"])
def test_source_view_always_reports_the_capabilities_of_its_settings(source_type: str) -> None:
    configured = settings(source_type=source_type)
    expected = configured.capabilities
    health = SourceHealth(state="connected")
    # Earlier callers omitted the capabilities, or passed the ones from the settings.
    for source in (
        MeshCoreSource("fictional", 1, configured),
        MeshCoreSource("fictional", 1, configured, health),
        MeshCoreSource("fictional", 1, configured, health, expected),
        MeshCoreSource("fictional", 1, configured, capabilities=()),
    ):
        assert source.capabilities == asdict(source)["capabilities"] == expected

    for contradiction in (("transmit",), (*expected, "transmit"), expected[:-1], expected[::-1]):
        with pytest.raises(SourceError) as raised:
            MeshCoreSource("fictional", 1, configured, capabilities=contradiction)
        assert raised.value.code == "invalid_meshcore_capabilities"
