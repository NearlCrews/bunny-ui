"""The first bytes of an app connection that the publisher passes on.

The publisher is the only sender. It uses version 2 of the PROXY protocol, which has room for
a value of its own: the ID of the publication that the app connected to.
https://www.haproxy.org/download/3.2/doc/proxy-protocol.txt
"""

import asyncio
import ipaddress
import struct
from dataclasses import dataclass

SIGNATURE = b"\r\n\r\n\x00\r\nQUIT\n"
VERSION_AND_PROXY = 0x21
TCP4, TCP6 = 0x11, 0x21
# The first type that the protocol leaves to its users.
PUBLICATION_TLV = 0xE0
MAX_BODY = 256
MAX_ID = 36
HEADER_SECONDS = 5.0


class HeaderError(ValueError):
    """The connection did not begin as the publisher begins it."""


@dataclass(frozen=True)
class PublishedConnection:
    publication_id: str
    address: str


async def read_header(reader: asyncio.StreamReader) -> PublishedConnection:
    """Read exactly the header, so that the app's own bytes stay in the reader."""
    try:
        async with asyncio.timeout(HEADER_SECONDS):
            start = await reader.readexactly(16)
            signature, version, family, length = struct.unpack("!12sBBH", start)
            if signature != SIGNATURE or version != VERSION_AND_PROXY or length > MAX_BODY:
                raise HeaderError
            return _parse(family, await reader.readexactly(length))
    except asyncio.IncompleteReadError, TimeoutError, OSError:
        raise HeaderError from None


def _parse(family: int, body: bytes) -> PublishedConnection:
    size = {TCP4: 4, TCP6: 16}.get(family)
    # Two addresses and two ports, and then the values.
    if size is None or len(body) < 2 * size + 4:
        raise HeaderError
    address = str(ipaddress.ip_address(body[:size]))
    rest = body[2 * size + 4 :]
    found: list[str] = []
    while rest:
        if len(rest) < 3:
            raise HeaderError
        kind, length = struct.unpack("!BH", rest[:3])
        value, rest = rest[3 : 3 + length], rest[3 + length :]
        if len(value) != length:
            raise HeaderError
        if kind == PUBLICATION_TLV:
            if not 1 <= length <= MAX_ID or not value.isascii():
                raise HeaderError
            found.append(value.decode("ascii"))
    if len(found) != 1:
        raise HeaderError
    return PublishedConnection(found[0], address)
