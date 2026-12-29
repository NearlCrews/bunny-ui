"""Wire framing checks independent of protobuf serialization."""

import pytest
from bunnyui_meshtastic_direct.framing import FrameDecoder, FramingError, frame


def test_all_chunk_boundaries() -> None:
    # Literal golden framing independent of frame(), including magic in payload.
    wire = bytes.fromhex("94c300050a0394c30194c300023001")
    expected = [bytes.fromhex("0a0394c301"), bytes.fromhex("3001")]
    for boundary in range(len(wire) + 1):
        decoder = FrameDecoder()
        assert decoder.feed(wire[:boundary]) + decoder.feed(wire[boundary:]) == expected
        decoder.finish()
    decoder = FrameDecoder()
    assert [payload for value in wire for payload in decoder.feed(bytes([value]))] == expected
    decoder.finish()


def test_noise_oversize_and_zero_length_resynchronize() -> None:
    decoder = FrameDecoder()
    wire = b"log\x94\x94\xc3\xff\xff\x94\xc3\x00\x00" + frame(b"ok")
    assert decoder.feed(wire) == [b"ok"]
    assert decoder.errors > 0
    assert decoder.buffered_bytes == 0


def test_memory_is_bounded_for_large_chunk_and_limit_frame() -> None:
    decoder = FrameDecoder(startup_errors=1_000_000)
    assert decoder.feed(b"x" * 100_000) == []
    assert decoder.buffered_bytes == 0
    payload = b"x" * 512
    assert decoder.feed(frame(payload)[:-1]) == []
    assert decoder.buffered_bytes == 515
    assert decoder.feed(b"x") == [payload]
    assert frame(payload)[:4] == bytes.fromhex("94c30200")


def test_failure_is_permanent() -> None:
    decoder = FrameDecoder(max_errors=2, startup_errors=2)
    with pytest.raises(FramingError, match="budget"):
        decoder.feed(b"bad")
    assert decoder.closed
    with pytest.raises(FramingError, match="closed"):
        decoder.feed(frame(b"ok"))


def test_exhausted_budget_returns_frames_completed_in_the_same_chunk() -> None:
    decoder = FrameDecoder()
    wire = frame(b"valid") + frame(b"second") + b"x" * 64 + frame(b"unreachable")
    assert decoder.feed(wire) == [b"valid", b"second"]
    assert decoder.closed
    assert decoder.errors == 64
    assert decoder.buffered_bytes == 0
    with pytest.raises(FramingError, match="closed"):
        decoder.feed(frame(b"unreachable"))


def test_exhausted_budget_raises_when_the_chunk_completed_no_frame() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(frame(b"valid") + b"x" * 63) == [b"valid"]
    assert not decoder.closed
    with pytest.raises(FramingError, match="budget"):
        decoder.feed(b"x" + frame(b"unreachable"))
    assert decoder.closed


@pytest.mark.parametrize("wire", [b"\x94", b"\x94\xc3\x00", b"\x94\xc3\x00\x02x"])
def test_eof_rejects_partial_frames(wire: bytes) -> None:
    decoder = FrameDecoder()
    decoder.feed(wire)
    with pytest.raises(FramingError, match="truncated"):
        decoder.finish()


@pytest.mark.parametrize("payload", [b"", b"x" * 513])
def test_encoder_rejects_out_of_bounds(payload: bytes) -> None:
    with pytest.raises(FramingError):
        frame(payload)


def test_overlapping_magic_resynchronizes_after_bad_length() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(bytes.fromhex("94c394c30002") + b"ok") == [b"ok"]


def test_startup_console_and_separated_noise_do_not_exhaust_lifetime_budget() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b"boot log " * 100 + frame(b"first")) == [b"first"]
    for _ in range(100):
        assert decoder.feed(b"log\n" + frame(b"next")) == [b"next"]
    assert decoder.errors > 64
    with pytest.raises(FramingError, match="budget"):
        decoder.feed(b"x" * 64)


def test_startup_noise_is_still_bounded() -> None:
    with pytest.raises(FramingError, match="budget"):
        FrameDecoder().feed(b"x" * 4096)
