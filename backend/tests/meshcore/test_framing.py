"""Companion framing and repeater line splitting, independent of MeshCore contents."""

import pytest
from bunnyui_meshcore.framing import FrameDecoder, FramingError, LineDecoder, frame


def test_directions_use_different_markers_and_little_endian_lengths() -> None:
    assert frame(b"\x16\x03") == bytes.fromhex("3c02001603")
    assert frame(b"x" * 512)[:3] == bytes.fromhex("3c0002")
    # A command this side wrote must not decode as a frame from the radio.
    decoder = FrameDecoder()
    assert decoder.feed(frame(b"\x16\x03")) == ()
    assert decoder.errors == 5


def test_all_chunk_boundaries() -> None:
    # Literal frames, including the marker inside a payload.
    wire = bytes.fromhex("3e0300053e013e020088ff")
    expected = (bytes.fromhex("053e01"), bytes.fromhex("88ff"))
    for boundary in range(len(wire) + 1):
        decoder = FrameDecoder()
        assert decoder.feed(wire[:boundary]) + decoder.feed(wire[boundary:]) == expected
        assert decoder.errors == 0
        decoder.finish()
    decoder = FrameDecoder()
    assert tuple(item for value in wire for item in decoder.feed(bytes([value]))) == expected


@pytest.mark.parametrize("length", [b"\x00\x00", b"\x01\x02", b"\xff\xff"])
def test_impossible_lengths_resynchronize_on_the_next_marker(length: bytes) -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b"log> text\n>" + length + b">\x02\x00ok") == (b"ok",)
    assert decoder.errors > 0
    assert decoder.buffered_bytes == 0


def test_marker_inside_a_rejected_header_starts_the_real_frame() -> None:
    decoder = FrameDecoder()
    assert decoder.feed(b">\xff>\x02\x00ok") == (b"ok",)
    assert decoder.errors == 2


def test_frame_memory_is_bounded() -> None:
    decoder = FrameDecoder(startup_errors=1_000_000)
    assert decoder.feed(b"x" * 100_000) == ()
    assert decoder.buffered_bytes == 0
    assert decoder.feed(b">\x00\x02" + b"x" * 511) == ()
    assert decoder.buffered_bytes == 514
    assert decoder.feed(b"x") == (b"x" * 512,)


def test_exhausted_budget_keeps_completed_frames_then_stays_closed() -> None:
    decoder = FrameDecoder(max_errors=4)
    assert decoder.feed(b">\x02\x00ok" + b"x" * 4 + b">\x02\x00no") == (b"ok",)
    assert decoder.closed
    with pytest.raises(FramingError, match="closed"):
        decoder.feed(b">\x02\x00no")
    with pytest.raises(FramingError, match="budget"):
        FrameDecoder().feed(b"x" * 4096)


@pytest.mark.parametrize("wire", [b">", b">\x02", b">\x02\x00x"])
def test_eof_rejects_partial_frames(wire: bytes) -> None:
    decoder = FrameDecoder()
    assert decoder.feed(wire) == ()
    with pytest.raises(FramingError, match="truncated"):
        decoder.finish()


@pytest.mark.parametrize("payload", [b"", b"x" * 513])
def test_encoder_rejects_out_of_bounds(payload: bytes) -> None:
    with pytest.raises(FramingError):
        frame(payload)


def test_lines_survive_every_fragmentation_and_terminator() -> None:
    wire = b"ver\r\n  -> v1.19.0\r\n\n\nlast\n"
    expected = (b"ver", b"  -> v1.19.0", b"last")
    for boundary in range(len(wire) + 1):
        decoder = LineDecoder()
        assert decoder.feed(wire[:boundary]) + decoder.feed(wire[boundary:]) == expected
        decoder.finish()


def test_line_limit_is_inclusive_and_overlong_tails_never_become_lines() -> None:
    decoder = LineDecoder()
    assert decoder.feed(b"a" * 4096 + b"\n") == (b"a" * 4096,)
    assert decoder.errors == 0
    assert decoder.feed(b"b" * 4097) == ()
    assert decoder.buffered_bytes == 0
    # These bytes end the rejected line. They must not look like a new record.
    assert decoder.feed(b"-> v1.19.0\nnext\n") == (b"next",)
    assert decoder.errors == 1


def test_endless_noise_uses_no_memory_and_counts_once() -> None:
    decoder = LineDecoder(max_line=16)
    for _ in range(100):
        assert decoder.feed(b"\xff" * 1000) == ()
        assert decoder.buffered_bytes <= 16
    assert decoder.errors == 1
    with pytest.raises(FramingError, match="truncated"):
        decoder.finish()
    with pytest.raises(FramingError, match="closed"):
        decoder.feed(b"\n")


def test_partial_line_is_never_returned_at_eof() -> None:
    decoder = LineDecoder()
    assert decoder.feed(b"> partial") == ()
    with pytest.raises(FramingError, match="truncated"):
        decoder.finish()


@pytest.mark.parametrize("limit", [0, 4097])
def test_line_limit_cannot_exceed_the_contract(limit: int) -> None:
    with pytest.raises(ValueError, match="line limit"):
        LineDecoder(max_line=limit)
