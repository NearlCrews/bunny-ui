"""Repeater console queries, packet log lines, and honest coverage limits."""

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from bunnyui.domain.ingestion import MeshObservation
from bunnyui_meshcore.repeater import RepeaterSession, RepeaterSourceType
from bunnyui_meshcore.session import SessionError

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LOCAL = "a1" * 32
QUERIES = (
    b"ver\r",
    b"get public.key\r",
    b"get role\r",
    b"get name\r",
    b"get repeat\r",
    b"stats-core\r",
    b"stats-radio\r",
    b"stats-packets\r",
    b"board\r",
)
VERSION = (b"ver", b"  -> v1.19.0 (Build: 03-Dec-2026)")
KEY = (b"get public.key", b"  -> > " + LOCAL.upper().encode())
ROLE = (b"get role", b"  -> > repeater")
NAME = (b"get name", b"  -> > Hilltop")
REPEAT = (b"get repeat", b"  -> > on")
CORE = (
    b"stats-core",
    b'  -> {"battery_mv":4100,"uptime_secs":3600,"errors":0,"queue_len":2}',
)
RADIO = (
    b"stats-radio",
    b'  -> {"noise_floor":-112,"last_rssi":-80,"last_snr":5.25,"tx_air_secs":10,"rx_air_secs":20}',
)
PACKETS = (
    b"stats-packets",
    b'  -> {"recv":9,"sent":4,"flood_tx":3,"direct_tx":1,"flood_rx":7,"direct_rx":2,'
    b'"recv_errors":5}',
)
BOARD = (b"board", b"  -> Fictional board")
IDENTITY = (*VERSION, *KEY, *ROLE)
HANDSHAKE = (*IDENTITY, *NAME, *REPEAT, *CORE, *RADIO, *PACKETS, *BOARD)
PACKET = b"0900" + b"opaque".hex().encode()


def log_line(packet: bytes = PACKET, *, prefix: bytes = b"") -> bytes:
    return prefix + b"04:05:06 - 1/2/2020 U RAW: " + packet


def feed(
    session: RepeaterSession, lines: Iterable[bytes], at: datetime = NOW
) -> tuple[MeshObservation, ...]:
    async def run() -> tuple[MeshObservation, ...]:
        values: list[MeshObservation] = []
        for line in lines:
            values.extend(await session.consume(line, at))
        return tuple(values)

    return asyncio.run(run())


def started(
    source_type: RepeaterSourceType = "repeater_log", connection: str = "tcp"
) -> RepeaterSession:
    session = RepeaterSession(LOCAL, source_type, connection)
    assert session.start() == (QUERIES[:1] if connection == "serial" else QUERIES)
    return session


def ready_session(source_type: RepeaterSourceType = "repeater_log") -> RepeaterSession:
    session = started(source_type)
    feed(session, HANDSHAKE)
    assert session.ready and session.outstanding == 0
    return session


def test_only_exact_local_reads_are_ever_sent() -> None:
    session = started()
    with pytest.raises(SessionError, match="session_already_started"):
        session.start()
    feed(session, HANDSHAKE)
    assert session.probe() == QUERIES


def test_handshake_reports_identity_then_status() -> None:
    session = started("repeater_status")
    assert feed(session, (*VERSION, *KEY)) == ()
    assert session.pending_probe and not session.ready
    assert feed(session, ROLE) == ()
    assert session.ready and not session.pending_probe
    assert (session.public_key, session.firmware, session.role) == (LOCAL, "v1.19.0", "repeater")
    assert (session.liveness_sequence, session.last_liveness_at) == (1, NOW)
    (identity,) = feed(session, NAME)
    assert identity.packet_type == "local_identity"
    assert identity.key_claim is not None
    assert (identity.key_claim.name, identity.key_claim.role) == ("Hilltop", "repeater")
    assert feed(session, REPEAT) == ()
    assert session.repeat_enabled is True
    core, radio, packets = feed(session, (*CORE, *RADIO, *PACKETS, *BOARD))
    assert session.board == "Fictional board"
    assert {value.name: (round(value.value, 6), value.unit) for value in core.telemetry} == {
        "voltage": (4.1, "V"),
        "uptime": (3600.0, "s"),
        "transmit_queue": (2.0, "1"),
    }
    assert [value.name for value in radio.telemetry] == [
        "noise_floor",
        "transmit_airtime",
        "receive_airtime",
    ]
    assert [value.value for value in packets.telemetry] == [9.0, 4.0, 3.0, 1.0, 7.0, 2.0, 5.0]
    for value in (core, radio, packets):
        assert (value.packet_type, value.ingest_class) == ("local_status", "local_report")
        # The last RSSI and SNR belong to no identified packet.
        assert value.rssi_dbm is value.snr_db is None
    assert session.outstanding == 0 and session.unanswered_queries == 0


def test_log_packets_have_no_signal_and_ignore_the_console_clock() -> None:
    session = ready_session()
    (value,) = feed(session, (log_line(),))
    assert (value.packet_type, value.gateway_key) == ("txt_msg", LOCAL)
    assert value.sender_key is value.rssi_dbm is value.snr_db is None
    assert {"signal_not_reported", "repeater_packet_log"} <= set(value.notes)
    assert value.received_at == NOW and value.reported_at is None
    assert session.packet_logs == 1


def test_early_log_packets_wait_for_the_verified_identity() -> None:
    session = started()
    assert feed(session, (log_line(), *VERSION, *KEY, log_line(PACKET + b"01"))) == ()
    held = feed(session, ROLE)
    assert len(held) == 2
    assert all("received_before_identity_verification" in value.notes for value in held)


def test_status_mode_never_claims_packet_coverage() -> None:
    session = ready_session("repeater_status")
    assert feed(session, (log_line(),)) == ()
    assert session.last_reason == "packet_log_ignored_in_status_mode"
    assert session.packet_logs == session.packet_log_records_seen == 0


def test_partial_command_echo_can_precede_a_log_line() -> None:
    session = started()
    feed(session, (*VERSION, *KEY))
    feed(session, (log_line(prefix=b"get ro"), log_line(prefix=b"xyz")))
    assert (session.packet_logs, session.malformed_lines) == (1, 1)
    assert len(feed(session, (*ROLE, *NAME, *REPEAT, *CORE, *RADIO, *PACKETS))) == 5
    # Nothing is pending now, so the same prefix can only be damage.
    assert feed(session, (log_line(prefix=b"get ro"),)) == ()
    assert session.last_reason == "malformed_packet_log"


@pytest.mark.parametrize(
    ("line", "reason"),
    [
        (log_line(PACKET + b"0"), "malformed_packet_log"),
        (log_line(PACKET + b" 00"), "malformed_packet_log"),
        (log_line(b"zz"), "malformed_packet_log"),
        (log_line(b"00" * 255), "malformed_packet_log"),
        (b" U RAW: " + PACKET, "malformed_packet_log"),
        (log_line(b"09"), "packet_truncated"),
        (log_line(b"490078"), "unsupported_packet_version"),
    ],
)
def test_damaged_log_lines_are_counted_and_not_fatal(line: bytes, reason: str) -> None:
    session = ready_session()
    assert feed(session, (line,)) == ()
    assert (session.last_reason, session.malformed_lines) == (reason, 1)
    # A damaged line is still evidence that this build logs packets.
    assert (session.packet_log_records_seen, session.invalid_records) == (1, 1)
    assert len(feed(session, (log_line(),))) == 1
    assert (session.packet_log_records_seen, session.packet_logs) == (2, 1)


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ((b"  -> v1.17.0 (Build: 01-Jan-2025)",), "unsupported_firmware"),
        ((b"  -> v1.20.0 (Build: 01-Jan-2027)",), "unsupported_firmware"),
        ((b"  -> Unknown command",), "repeater_identity_unavailable"),
        ((b"ver", b"get public.key"), "repeater_identity_unavailable"),
        ((*VERSION, b"  -> > " + b"b2" * 32), "radio_identity_mismatch"),
        ((*VERSION, b"  -> > a1a1a1a1"), "radio_identity_mismatch"),
        ((*VERSION, *KEY, b"  -> > room_server"), "unsupported_repeater_role"),
    ],
)
def test_unverified_repeaters_fail_closed(lines: tuple[bytes, ...], reason: str) -> None:
    session = started()
    with pytest.raises(SessionError, match=reason):
        feed(session, (log_line(), *lines))
    assert not session.ready and not session.pending_probe
    with pytest.raises(SessionError, match="session_closed"):
        feed(session, IDENTITY)


def test_only_the_line_that_crosses_the_budget_is_still_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = (log_line(), *VERSION, *KEY, b"get role")
    monkeypatch.setattr("bunnyui_meshcore.session.MAX_STARTUP_RECORDS", len(lines))
    session = started()
    feed(session, lines)
    # The last reply would complete the identity, but the startup has already ended.
    for line in (log_line(), log_line(), log_line(b"zz"), ROLE[1]):
        with pytest.raises(SessionError, match="handshake_budget_exceeded"):
            feed(session, (line,))
        assert (session.packet_log_records_seen, session.startup_dropped) == (2, 2)
    assert not session.ready and session.role is None and session.invalid_records == 0


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        (IDENTITY, None),
        ((*VERSION, *KEY, b"get role", b"  -> > room_server"), "unsupported_repeater_role"),
        ((*VERSION, b"get public.key", b"  -> > " + b"b2" * 32), "radio_identity_mismatch"),
        ((b"ver", b"  -> v1.17.0 (Build: 01-Jan-2025)"), "unsupported_firmware"),
    ],
)
def test_an_identity_reply_that_crosses_the_budget_keeps_its_own_outcome(
    monkeypatch: pytest.MonkeyPatch, lines: tuple[bytes, ...], reason: str | None
) -> None:
    # The packet before these lines makes the last one cross the budget.
    monkeypatch.setattr("bunnyui_meshcore.session.MAX_STARTUP_RECORDS", len(lines))
    session = started()
    feed(session, (log_line(), *lines[:-1]))
    if reason is None:
        (held,) = feed(session, lines[-1:])
        assert "received_before_identity_verification" in held.notes
        assert session.ready and session.startup_dropped == 0
        return
    with pytest.raises(SessionError, match=reason):
        feed(session, lines[-1:])
    assert not session.ready and session.startup_dropped == 1


@pytest.mark.parametrize(
    "lines",
    [
        (),
        (b"boot: fictional radio init", b"\xff\xfe\x00"),
        (b"er", b"  -> Unknown command"),
        (b"  -> ??: er",),
        (b"  -> Error: fictional boot failure",),
        (b"  -> v1.19.0 (Build: 03-D",),
    ],
)
def test_serial_boot_damage_is_recovered_by_greeting_again(lines: tuple[bytes, ...]) -> None:
    session = started(connection="serial")
    assert feed(session, lines) == ()
    assert session.pending_probe and session.outstanding == 1
    assert session.follow_up() == ()
    assert session.retry_start() == QUERIES[:1]
    assert feed(session, (log_line(), *VERSION)) == ()
    # The remaining exact reads are handed over once, in their usual order.
    assert (session.follow_up(), session.follow_up()) == (QUERIES[1:], ())
    # A delayed answer to the first greeting answers none of them.
    (held,) = feed(session, (*VERSION, *KEY, *ROLE))
    assert "received_before_identity_verification" in held.notes
    assert session.ready and session.malformed_lines == 0
    assert len(feed(session, (*NAME, *REPEAT, *CORE, *RADIO, *PACKETS))) == 4
    with pytest.raises(SessionError, match="startup_not_pending"):
        session.retry_start()


def test_serial_greeting_can_restart_a_partial_identity() -> None:
    session = started(connection="serial")
    feed(session, (*VERSION, *KEY))
    assert session.firmware is not None and session.public_key == LOCAL
    assert session.retry_start() == QUERIES[:1] and session.follow_up() == ()
    # A late answer from before the restart proves nothing until the version repeats.
    assert feed(session, ROLE) == () and not session.ready
    feed(session, VERSION)
    assert session.follow_up() == QUERIES[1:]
    feed(session, (*KEY, *ROLE))
    assert session.ready and session.liveness_sequence == 1


@pytest.mark.parametrize(
    ("lines", "reason"),
    [
        ((b"  -> v1.17.0 (Build: 01-Jan-2025)",), "unsupported_firmware"),
        ((*VERSION, b"  -> > " + b"b2" * 32), "radio_identity_mismatch"),
        ((*VERSION, b"  -> Unknown command"), "repeater_identity_unavailable"),
        ((*VERSION, b"get role"), "repeater_identity_unavailable"),
        ((*VERSION, *KEY, b"  -> > room_server"), "unsupported_repeater_role"),
    ],
)
def test_serial_recovery_does_not_excuse_a_wrong_radio(
    lines: tuple[bytes, ...], reason: str
) -> None:
    session = started(connection="serial")
    with pytest.raises(SessionError, match=reason):
        feed(session, (b"  -> Unknown command", *lines))
    with pytest.raises(SessionError, match="startup_not_pending"):
        session.retry_start()


def test_serial_probe_after_verification_is_strict() -> None:
    session = started(connection="serial")
    feed(session, HANDSHAKE)
    assert session.ready and session.probe() == QUERIES
    with pytest.raises(SessionError, match="repeater_identity_unavailable"):
        feed(session, (b"  -> Unknown command",))
    assert not session.ready


def test_console_noise_answers_nothing() -> None:
    session = started()
    assert feed(session, (b"boot: radio ok", b"\xff\xfe", b"> repeater")) == ()
    assert session.last_reason == "unrequested_line_discarded"
    assert session.outstanding == len(QUERIES)
    feed(session, IDENTITY)
    assert session.ready


@pytest.mark.parametrize(
    ("line", "board"),
    [
        (b"  -> Fictional board", "Fictional board"),
        (b"Fictional board", None),
        (b"  -> Unknown command: board", None),
        (b"  -> > on", None),
        (b"  -> " + b"x" * 41, None),
    ],
)
def test_only_a_marked_reply_names_the_board(line: bytes, board: str | None) -> None:
    session = started()
    feed(session, (*HANDSHAKE[:-2], b"board", line))
    assert session.board == board and session.ready


def test_missing_optional_replies_do_not_block_identity() -> None:
    session = started()
    feed(session, IDENTITY)
    (identity,) = feed(session, (b"get name", b"  -> Error"))
    assert identity.key_claim is not None and identity.key_claim.name is None
    # The next echo shows that the console moved past the unanswered command.
    (status,) = feed(session, (b"get repeat", *CORE))
    assert status.packet_type == "local_status"
    assert session.repeat_enabled is None and session.unanswered_queries == 2
    assert session.ready


@pytest.mark.parametrize("name", [b"ver", b"x U RAW: 0900", b"{}", b"Unknown command"])
def test_a_name_cannot_imitate_another_reply(name: bytes) -> None:
    session = started()
    (identity,) = feed(session, (*IDENTITY, b"get name", b"  -> > " + name))
    assert identity.key_claim is not None
    assert identity.key_claim.name == name.decode()
    assert session.packet_logs == session.malformed_lines == 0


@pytest.mark.parametrize(
    "reply",
    [
        b'{"battery_mv":0,"uptime_secs":true,"queue_len":-1}',
        b'{"battery_mv":"4100","uptime_secs":1.5}',
        b'{"uptime_secs":4294967296}',
        b'{"uptime_secs":NaN}',
        b'{"last_rssi":-80,"last_snr":5}',
        b"{not json}",
        b'{"a":' + b"[" * 3000 + b"}",
    ],
)
def test_unusable_statistics_are_not_reported(reply: bytes) -> None:
    session = started()
    feed(session, (*IDENTITY, *NAME, *REPEAT))
    assert feed(session, (b"stats-core", b"  -> " + reply)) == ()
    assert session.last_reason == "malformed_status_reply" and session.ready
    assert session.invalid_records == 1


def test_late_reply_does_not_break_the_next_probe() -> None:
    session = started()
    feed(session, HANDSHAKE[:-2])
    assert session.outstanding == 1
    session.probe()
    assert session.unanswered_queries == 1 and session.pending_probe
    with pytest.raises(SessionError, match="probe_in_progress"):
        session.probe()
    assert feed(session, (PACKETS[1],)) == ()
    assert session.last_reason == "unrequested_line_discarded" and session.ready
    later = NOW + timedelta(minutes=1)
    values = feed(session, HANDSHAKE, later)
    # An unchanged identity is not reported again.
    assert [value.packet_type for value in values] == ["local_status"] * 3
    assert (session.liveness_sequence, session.last_liveness_at) == (2, later)


def test_probe_rejects_changed_firmware() -> None:
    session = ready_session()
    session.probe()
    with pytest.raises(SessionError, match="radio_firmware_changed"):
        feed(session, (b"ver", b"  -> v1.19.1 (Build: 04-Dec-2026)"))
    assert not session.ready


def test_invalid_caller_input_is_rejected() -> None:
    with pytest.raises(SessionError, match="invalid_expected_identity"):
        RepeaterSession("a1", "repeater_log", "serial")
    with pytest.raises(SessionError, match="invalid_repeater_source_type"):
        RepeaterSession(LOCAL, cast(RepeaterSourceType, "companion"), "serial")
    session = RepeaterSession(LOCAL, "repeater_log", "serial")
    with pytest.raises(SessionError, match="session_not_started"):
        feed(session, VERSION)
    session.start()
    with pytest.raises(SessionError, match="session_not_ready"):
        session.probe()
    with pytest.raises(SessionError, match="invalid_receive_time"):
        feed(session, VERSION, NOW.replace(tzinfo=None))
    with pytest.raises(SessionError, match="console_line_size_limit"):
        feed(session, (b"x" * 4097,))
