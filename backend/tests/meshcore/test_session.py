"""Companion handshake, passive command allowlist, and bounded session state."""

import asyncio
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.ingestion import MeshObservation
from bunnyui_meshcore.session import (
    MAX_BUFFERED_OBSERVATIONS,
    MAX_CONTACTS,
    MAX_STARTUP_BYTES,
    MAX_STARTUP_RECORDS,
    CompanionSession,
    SessionError,
)

NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)
LOCAL = "a1" * 32
PEER = "b2" * 32
STARTUP = (bytes.fromhex("1603"), bytes.fromhex("0103202020202020") + b"BunnyUI")


def self_info(key: str = LOCAL, name: bytes = b"Base") -> bytes:
    location = (42_000_000, -83_000_000)
    return (
        b"\x05\x01\x16\x16"
        + bytes.fromhex(key)
        + b"".join(value.to_bytes(4, "little", signed=True) for value in location)
        + bytes(4)
        + (910_525).to_bytes(4, "little")
        + (62_500).to_bytes(4, "little")
        + b"\x07\x05"
        + name
    )


def device_info(version: bytes = b"v1.19.0") -> bytes:
    return b"\x0d\x0e\xaf\x28" + bytes(4 + 12 + 40) + version.ljust(20, b"\0") + b"\0\0"


def contact(key: str = PEER, *, code: int = 3, kind: int = 2) -> bytes:
    return (
        bytes([code])
        + bytes.fromhex(key)
        + bytes([kind, 0, 0xFF])
        + bytes(64)
        + b"Hilltop".ljust(32, b"\0")
        + bytes(16)
    )


def contact_start(count: int) -> bytes:
    return b"\x02" + count.to_bytes(4, "little")


def packet_log(packet: bytes, *, snr: int = 0xF3, rssi: int = 0xA5) -> bytes:
    return bytes([0x88, snr, rssi]) + packet


def text_packet(number: int = 0) -> bytes:
    return b"\x09\x00" + number.to_bytes(2, "little") + b"opaque"


def advert_packet(key: str = PEER) -> bytes:
    return b"\x11\x00" + bytes.fromhex(key) + bytes(4) + b"\x5a" * 64 + b"\x02"


def feed(
    session: CompanionSession, frames: Iterable[bytes], at: datetime = NOW
) -> tuple[MeshObservation, ...]:
    async def run() -> tuple[MeshObservation, ...]:
        values: list[MeshObservation] = []
        for payload in frames:
            values.extend(await session.consume(payload, at))
        return tuple(values)

    return asyncio.run(run())


def ready_session() -> CompanionSession:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    feed(session, (device_info(), self_info()))
    assert session.ready
    return session


def test_startup_sends_only_two_local_reads_once() -> None:
    session = CompanionSession(LOCAL.upper(), "serial")
    with pytest.raises(SessionError, match="session_not_started"):
        feed(session, (self_info(),))
    assert session.start() == STARTUP
    assert session.pending_probe and not session.ready
    with pytest.raises(SessionError, match="session_already_started"):
        session.start()


@pytest.mark.parametrize("device_first", [True, False])
def test_readiness_needs_both_replies_in_either_order(device_first: bool) -> None:
    replies = (device_info(), self_info())
    first, second = replies if device_first else replies[::-1]
    session = CompanionSession(LOCAL, "serial")
    session.start()
    assert feed(session, (first,)) == ()
    assert not session.ready and session.liveness_sequence == 0
    (value,) = feed(session, (second,))
    assert session.ready and not session.pending_probe
    assert (session.public_key, session.firmware) == (LOCAL, "v1.19.0")
    assert (session.liveness_sequence, session.last_liveness_at) == (1, NOW)
    assert (value.packet_type, value.ingest_class) == ("local_identity", "local_report")
    assert value.sender_key == value.gateway_key == LOCAL
    assert value.key_claim is not None
    assert (value.key_claim.name, value.key_claim.firmware) == ("Base", "v1.19.0")
    assert value.position is not None and value.position.latitude == 42.0


def test_early_packets_wait_for_the_verified_identity() -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    assert feed(session, (packet_log(text_packet(1)), device_info())) == ()
    held, identity = feed(session, (self_info(),))
    assert held.packet_type == "txt_msg" and held.gateway_key == LOCAL
    assert "received_before_identity_verification" in held.notes
    assert identity.packet_type == "local_identity"
    (live,) = feed(session, (packet_log(text_packet(2)),))
    assert "received_before_identity_verification" not in live.notes


def test_startup_buffer_is_bounded_and_counts_its_losses() -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    count = MAX_BUFFERED_OBSERVATIONS + 5
    feed(session, (packet_log(text_packet(number)) for number in range(count)))
    assert session.startup_dropped == 5
    released = feed(session, (device_info(), self_info()))
    assert len(released) == MAX_BUFFERED_OBSERVATIONS + 1
    assert session.packet_logs == count


@pytest.mark.parametrize(
    ("payload", "accepted"),
    [(b"\xff", MAX_STARTUP_RECORDS), (b"\xff" * 512, MAX_STARTUP_BYTES // 512)],
)
def test_startup_budget_is_inclusive(payload: bytes, accepted: int) -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    feed(session, (payload for _ in range(accepted)))
    with pytest.raises(SessionError, match="handshake_budget_exceeded"):
        feed(session, (payload,))
    with pytest.raises(SessionError, match="handshake_budget_exceeded"):
        feed(session, (self_info(),))


def test_only_the_record_that_crosses_the_budget_is_still_decoded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("bunnyui_meshcore.session.MAX_STARTUP_RECORDS", 2)
    session = CompanionSession(LOCAL, "serial")
    session.start()
    feed(session, (packet_log(text_packet(1)), device_info()))
    # The last reply would complete the identity, but the startup has already ended.
    for payload in (packet_log(text_packet(2)), packet_log(text_packet(3)), b"\x88", self_info()):
        with pytest.raises(SessionError, match="handshake_budget_exceeded"):
            feed(session, (payload,))
        assert (session.packet_log_records_seen, session.startup_dropped) == (2, 2)
    assert not session.ready and session.public_key is None and session.invalid_records == 0


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (self_info(), None),
        (self_info(PEER), "radio_identity_mismatch"),
        (device_info(b"v1.17.0"), "unsupported_firmware"),
    ],
)
def test_an_identity_reply_that_crosses_the_budget_keeps_its_own_outcome(
    monkeypatch: pytest.MonkeyPatch, reply: bytes, reason: str | None
) -> None:
    monkeypatch.setattr("bunnyui_meshcore.session.MAX_STARTUP_RECORDS", 2)
    session = CompanionSession(LOCAL, "serial")
    session.start()
    feed(session, (packet_log(text_packet()), device_info()))
    if reason is None:
        held, identity = feed(session, (reply,))
        assert (held.packet_type, identity.packet_type) == ("txt_msg", "local_identity")
        assert session.ready and session.startup_dropped == 0
        return
    with pytest.raises(SessionError, match=reason):
        feed(session, (reply,))
    assert not session.ready and session.startup_dropped == 1


def test_wrong_radio_closes_the_session_and_discards_its_packets() -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    feed(session, (packet_log(text_packet()), device_info()))
    with pytest.raises(SessionError, match="radio_identity_mismatch"):
        feed(session, (self_info(PEER),))
    assert not session.ready and session.public_key is None
    with pytest.raises(SessionError, match="session_closed"):
        feed(session, (self_info(),))
    with pytest.raises(SessionError, match="session_not_ready"):
        session.contacts_request()


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (device_info(b"v1.17.0"), "unsupported_firmware"),
        (device_info(b"v1.20.0"), "unsupported_firmware"),
        (device_info()[:-1], "malformed_device_info"),
        (self_info()[:40], "malformed_self_info"),
        (b"\x01\x01", "radio_command_rejected"),
    ],
)
def test_failed_startup_is_terminal(payload: bytes, reason: str) -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    with pytest.raises(SessionError, match=reason):
        feed(session, (payload,))
    with pytest.raises(SessionError, match="session_closed"):
        feed(session, (device_info(),))


def test_only_solicited_pairs_advance_liveness() -> None:
    session = ready_session()
    later = NOW + timedelta(seconds=30)
    assert feed(session, (device_info(), self_info()), later) == ()
    assert (session.liveness_sequence, session.last_liveness_at) == (1, NOW)
    assert session.probe() == STARTUP
    with pytest.raises(SessionError, match="probe_in_progress"):
        session.probe()
    feed(session, (self_info(), self_info(), packet_log(text_packet())), later)
    assert session.liveness_sequence == 1 and session.pending_probe
    assert feed(session, (device_info(),), later) == ()
    assert (session.liveness_sequence, session.last_liveness_at) == (2, later)


def test_probe_reports_a_changed_name_and_rejects_changed_firmware() -> None:
    session = ready_session()
    session.probe()
    (value,) = feed(session, (device_info(), self_info(name=b"Renamed")))
    assert value.key_claim is not None and value.key_claim.name == "Renamed"
    session.probe()
    with pytest.raises(SessionError, match="radio_firmware_changed"):
        feed(session, (device_info(b"v1.19.1"),))
    assert not session.ready


def test_contacts_are_requested_once_and_only_after_readiness() -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    for request in (session.contacts_request, session.probe):
        with pytest.raises(SessionError, match="session_not_ready"):
            request()
    feed(session, (device_info(), self_info()))
    assert feed(session, (contact_start(1), contact())) == ()
    assert session.last_reason == "unrequested_frame_discarded"
    assert session.contacts_request() == b"\x04"
    with pytest.raises(SessionError, match="contacts_already_requested"):
        session.contacts_request()
    (value,) = feed(session, (contact_start(1), contact()))
    assert (value.packet_type, value.ingest_class) == ("contact", "device_cache")
    assert (value.sender_key, value.gateway_key) == (PEER, LOCAL)
    assert session.contact_state == "receiving"
    feed(session, (b"\x04" + bytes(4),))
    assert session.contact_state == "complete"


def test_known_contact_matches_follow_additions_and_deletions() -> None:
    session = ready_session()
    note = "advert_key_matches_radio_contact"
    (before,) = feed(session, (packet_log(advert_packet()),))
    assert note not in before.notes
    # The radio also pushes newly heard nodes in the contact layout.
    saved, after = feed(session, (contact(code=0x8A), packet_log(advert_packet())))
    assert saved.packet_type == "contact"
    assert note in after.notes and after.sender_key is None
    (removed,) = feed(session, (b"\x8f" + bytes.fromhex(PEER), packet_log(advert_packet())))
    assert note not in removed.notes


def test_transient_and_malformed_contacts_do_not_end_a_listing() -> None:
    session = ready_session()
    session.contacts_request()
    assert feed(session, (contact_start(3), contact(kind=0))) == ()
    assert session.last_reason == "transient_contact_skipped"
    assert feed(session, (contact()[:-1],)) == ()
    assert (session.last_reason, session.malformed_frames) == ("malformed_contact", 1)
    assert len(feed(session, (contact(),))) == 1


def test_contact_catalog_is_bounded_by_its_claim_and_its_records() -> None:
    session = ready_session()
    session.contacts_request()
    with pytest.raises(SessionError, match="contact_catalog_limit"):
        feed(session, (contact_start(MAX_CONTACTS + 1),))

    session = ready_session()
    session.contacts_request()
    feed(session, (contact_start(MAX_CONTACTS),))
    assert len(feed(session, (contact() for _ in range(MAX_CONTACTS)))) == MAX_CONTACTS
    with pytest.raises(SessionError, match="contact_catalog_limit"):
        feed(session, (contact(),))


def test_probe_marks_an_unfinished_listing_as_interrupted() -> None:
    session = ready_session()
    session.contacts_request()
    feed(session, (contact_start(2), contact()))
    session.probe()
    assert session.contact_state == "interrupted"
    # A record that was already in flight is still valid.
    assert len(feed(session, (contact("c3" * 32), device_info(), self_info()))) == 1
    assert session.contact_state == "interrupted"
    feed(session, (b"\x04" + bytes(4),))
    assert session.contact_state == "complete"


@pytest.mark.parametrize(
    ("frames", "state"),
    [
        ((contact_start(0),), "complete"),
        ((contact_start(2), contact(), contact("c3" * 32, kind=0)), "complete"),
        # A contact that the radio adds during the listing can exceed its count.
        ((contact_start(1), contact(), contact("c3" * 32)), "complete"),
        ((contact_start(2), contact()), "partial"),
        ((contact_start(2), contact(), contact("c3" * 32)[:-1]), "partial"),
        ((contact_start(1), contact(), contact("c3" * 32)[:-1]), "partial"),
        ((contact_start(2), contact(), contact()), "partial"),
        ((contact_start(1)[:-1], contact()), "partial"),
        ((contact(),), "partial"),
        ((), "partial"),
    ],
)
def test_only_a_listing_with_every_announced_contact_is_complete(
    frames: tuple[bytes, ...], state: str
) -> None:
    session = ready_session()
    session.contacts_request()
    feed(session, frames)
    assert session.listing_contacts
    feed(session, (b"\x04" + bytes(4),))
    assert session.contact_state == state and not session.listing_contacts
    assert session.last_reason == ("contact_catalog_partial" if state == "partial" else None)
    # A second end frame belongs to no listing and changes nothing.
    feed(session, (b"\x04" + bytes(4),))
    assert session.contact_state == state
    assert session.last_reason == "unrequested_frame_discarded"


def test_expired_listing_stays_distinct_from_an_interrupted_one() -> None:
    session = ready_session()
    session.contacts_request()
    feed(session, (contact_start(2), contact()))
    session.expire_contacts()
    session.probe()
    assert session.contact_state == "expired" and session.contact_records == 1
    assert len(feed(session, (contact("c3" * 32), device_info(), self_info()))) == 1
    assert session.contact_state == "expired"
    session.expire_contacts()
    feed(session, (b"\x04" + bytes(4),))
    assert session.contact_state == "complete"


@pytest.mark.parametrize("answered", [device_info(), self_info()])
def test_startup_retry_keeps_the_answer_that_a_restart_did_not_lose(answered: bytes) -> None:
    session = CompanionSession(LOCAL, "serial")
    with pytest.raises(SessionError, match="startup_not_pending"):
        session.retry_start()
    session.start()
    feed(session, (answered,))
    assert not session.ready and session.retry_start() == STARTUP
    assert len(feed(session, (device_info(), self_info()))) == 1
    assert session.ready and session.liveness_sequence == 1 and session.follow_up() == ()
    with pytest.raises(SessionError, match="startup_not_pending"):
        session.retry_start()


@pytest.mark.parametrize(
    ("payload", "invalid"),
    [
        (self_info()[:40], 1),
        (device_info()[:-1], 1),
        (b"", 1),
        # A readable reply can end the session without being a damaged record.
        (device_info(b"v1.17.0"), 0),
        (self_info(PEER), 0),
    ],
)
def test_a_failing_frame_is_counted_once_when_it_was_damaged(payload: bytes, invalid: int) -> None:
    session = CompanionSession(LOCAL, "serial")
    session.start()
    with pytest.raises(SessionError):
        feed(session, (payload,))
    assert session.invalid_records == invalid


def test_errors_after_readiness_are_not_fatal() -> None:
    session = ready_session()
    session.contacts_request()
    feed(session, (b"\x01\x04",))
    assert session.contact_state == "unavailable"
    assert session.last_reason == "contact_catalog_unavailable"
    feed(session, (b"\x01\x01",))
    assert session.ready and session.last_reason == "radio_command_rejected"


@pytest.mark.parametrize(
    ("code", "reason"),
    [
        (7, "message_body_discarded"),
        (8, "message_body_discarded"),
        (16, "message_body_discarded"),
        (17, "message_body_discarded"),
        (27, "message_body_discarded"),
        (14, "secret_frame_discarded"),
        (18, "secret_frame_discarded"),
        (28, "secret_frame_discarded"),
        (0x83, "unrequested_frame_discarded"),
        (0xFE, "unsupported_radio_frame"),
    ],
)
def test_private_and_unknown_frames_leave_no_trace(code: int, reason: str) -> None:
    session = ready_session()
    body = b"PRIVATE-FRAME-BODY"
    assert feed(session, (bytes([code]) + body,)) == ()
    assert session.last_reason == reason and session.ready
    state = repr(vars(session))
    assert "PRIVATE" not in state and body.hex() not in state


def test_malformed_radio_traffic_never_ends_the_session() -> None:
    session = ready_session()
    assert feed(session, (b"\x88\x00\xa5",)) == ()
    assert session.last_reason == "packet_log_truncated"
    assert feed(session, (packet_log(b"\x49\x00x"),)) == ()
    assert session.last_reason == "unsupported_packet_version"
    assert (session.malformed_frames, session.packet_logs) == (2, 0)
    assert session.packet_log_records_seen == 2
    assert len(feed(session, (packet_log(text_packet()),))) == 1
    feed(session, (b"\xfe\x01",))
    assert (session.unknown_frames, session.invalid_records) == (1, 3)
    assert session.packet_log_records_seen == 3


def test_signal_bytes_are_signed_and_wrapped_values_stay_unknown() -> None:
    session = ready_session()
    (normal,) = feed(session, (packet_log(text_packet()),))
    assert (normal.snr_db, normal.rssi_dbm) == (-3.25, -91.0)
    (edge,) = feed(session, (packet_log(text_packet(), snr=0x7F, rssi=0x80),))
    assert (edge.snr_db, edge.rssi_dbm) == (31.75, -128.0)
    for rssi in (0x00, 0x7F):
        (wrapped,) = feed(session, (packet_log(text_packet(), rssi=rssi),))
        assert wrapped.rssi_dbm is None and wrapped.snr_db == -3.25
        assert "rssi_out_of_range" in wrapped.notes


@pytest.mark.parametrize("payload", [b"", b"\x88" + bytes(512)])
def test_frame_size_is_checked_for_transports_without_framing(payload: bytes) -> None:
    with pytest.raises(SessionError, match="radio_frame_size_limit"):
        feed(ready_session(), (payload,))


def test_invalid_caller_input_is_rejected() -> None:
    for key in ("", "a1" * 31, "00" * 32, "zz" * 32):
        with pytest.raises(SessionError, match="invalid_expected_identity"):
            CompanionSession(key, "serial")
    with pytest.raises(SessionError, match="invalid_receive_time"):
        feed(ready_session(), (self_info(),), NOW.replace(tzinfo=None))
