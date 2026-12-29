"""The first bytes of a connection from the publisher."""

import asyncio
import ipaddress
import struct

import pytest
from bunnyui.runtime.publication_header import (
    PUBLICATION_TLV,
    SIGNATURE,
    TCP4,
    TCP6,
    HeaderError,
    PublishedConnection,
    read_header,
)

PHONE = "100.64.0.7"


def value(kind: int, body: bytes) -> bytes:
    return struct.pack("!BH", kind, len(body)) + body


def header(
    address: str = PHONE, *values: bytes, family: int | None = None, start: int = 0x21
) -> bytes:
    ip = ipaddress.ip_address(address)
    body = ip.packed * 2 + struct.pack("!HH", 50000, 4403) + b"".join(values)
    kind = family or (TCP4 if ip.version == 4 else TCP6)
    return SIGNATURE + struct.pack("!BBH", start, kind, len(body)) + body


def read(raw: bytes, *, end: bool = True) -> tuple[PublishedConnection, bytes]:
    async def scenario() -> tuple[PublishedConnection, bytes]:
        reader = asyncio.StreamReader()
        reader.feed_data(raw)
        if end:
            reader.feed_eof()
        return await read_header(reader), await reader.read()

    return asyncio.run(scenario())


NAME = value(PUBLICATION_TLV, b"publication-one")


def test_the_header_names_the_app_and_leaves_its_bytes() -> None:
    app = b"\x94\xc3 the app's own bytes"
    assert read(header(PHONE, NAME) + app) == (PublishedConnection("publication-one", PHONE), app)
    six = "fd7a:115c:a1e0::7"
    assert read(header(six, value(0x04, b"padding"), NAME))[0].address == six


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b"\x94\xc3\x00\x02\x18\x01" * 8,
        header(PHONE),
        header(PHONE, NAME, NAME),
        header(PHONE, NAME, start=0x20),
        header(PHONE, NAME, family=0x12),
        header(PHONE, value(PUBLICATION_TLV, b"")),
        header(PHONE, value(PUBLICATION_TLV, b"x" * 37)),
        header(PHONE, value(PUBLICATION_TLV, b"\xff")),
        header(PHONE, NAME, b"\xe0"),
        header(PHONE, struct.pack("!BH", PUBLICATION_TLV, 90) + b"short"),
        header(PHONE, NAME, value(0x04, b"x" * 300)),
        header(PHONE, NAME)[:-3],
    ],
)
def test_any_other_start_is_refused(raw: bytes) -> None:
    with pytest.raises(HeaderError):
        read(raw)


def test_a_silent_connection_does_not_wait_forever(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("bunnyui.runtime.publication_header.HEADER_SECONDS", 0.05)
    with pytest.raises(HeaderError):
        read(SIGNATURE, end=False)
