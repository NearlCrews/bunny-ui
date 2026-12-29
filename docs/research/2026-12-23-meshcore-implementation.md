# MeshCore implementation inputs

Verified December 23, 2026. This record distinguishes selected implementation inputs from physical radio acceptance. No MeshCore radio was opened, configured, or flashed for this work.

## SDK and host access

[PyPI metadata](https://pypi.org/project/meshcore/2.3.25/) still identifies `meshcore` 2.3.25 as the latest published SDK. Its wheel SHA-256 is `7e0f8b0285dacae7c7c01c1fca68b864d586e503c8880f3f612d869f5f223c7a`, matching the previously inspected wheel. The MIT-licensed package resolves with the existing Python 3.14, Bleak 3.1.0, dbus-fast 5.2.0, and cryptography 51.0.1 environment. The lock adds its pycayennelpp, pycryptodome, and pyserial-asyncio-fast dependencies. Resolution is not lifecycle acceptance.

Context7 documentation for `/meshcore-dev/meshcore_py` has no exact 2.3.25 index and served current documentation. The exact release source therefore controls the SDK boundary. Its connection constructors own transport behavior and can scan, pair, or reconnect; the implementation uses a controlled parser boundary and BunnyUI-owned transport instead. Automatic message fetching, time setting, advertisements, channel-secret reads, and configuration writes are outside passive startup.

The SDK's raw parser exposes a convenience hash that differs from the firmware's packet identity. The implementation follows the firmware's immutable payload type and payload inputs, with path length included for trace packets. It preserves the shared privacy-key comparison boundary before durable storage. Path changes do not normally create new logical packets, and repeated content outside MeshCore's two-minute propagation interval creates a new occurrence.

The native serial descriptor and exact cached, paired BlueZ connection policy are extracted to a protocol-neutral shared package. Existing Meshtastic imports remain compatible. The initial extraction passed 87 existing transport, close-failure, private-daemon recovery, and native PTY tests. No physical handoff was repeated for that extraction.

## Wire behavior

The inspected [firmware revision](https://github.com/meshcore-dev/MeshCore/tree/0ec908371c9e3e6c9244edff323990cfcf794a88) supplies the [companion protocol](https://github.com/meshcore-dev/MeshCore/blob/0ec908371c9e3e6c9244edff323990cfcf794a88/docs/companion_protocol.md), [packet layout](https://github.com/meshcore-dev/MeshCore/blob/0ec908371c9e3e6c9244edff323990cfcf794a88/docs/packet_format.md), [packet identity](https://github.com/meshcore-dev/MeshCore/blob/0ec908371c9e3e6c9244edff323990cfcf794a88/src/Packet.cpp), and [advertisement signature message layout](https://github.com/meshcore-dev/MeshCore/blob/0ec908371c9e3e6c9244edff323990cfcf794a88/src/Mesh.cpp). Advertisements sign the public key, timestamp, and application data; the signature itself is omitted from the signed message. Standard defensive signature verification uses the existing library's [Ed25519 public-key API](https://cryptography.io/en/latest/hazmat/primitives/asymmetric/ed25519/), checked through Context7 for cryptography 51.0.1. This is protocol interoperability, not a new cryptographic implementation.

The pinned firmware's [public constants](https://github.com/meshcore-dev/MeshCore/blob/0ec908371c9e3e6c9244edff323990cfcf794a88/src/MeshCore.h) confirm a 32-byte maximum advertisement application payload. The parser checks that bound and required optional fields before standard signature verification. An invalid advertisement remains an unresolved traffic observation and cannot create or replace canonical node metadata or positions. Companion contact caches and local radio identity reports retain their separate, source-reported provenance.

The preparation record records the companion frame-size capture limitation, repeater logging format without signal values, and exact local CLI query boundary. Application receive time, device-reported time, and source capture gaps remain distinct. A local CLI reply without a nonce does not establish the correlated liveness proof used by Meshtastic.

Current releases, inspected source, supported fixture versions, and installed hardware are separate facts. the MeshCore repeater's remembered firmware does not establish current connection state or authorize maintenance. Any physical MeshCore handoff or logging-build flash requires its own identity check, protected backup, and operational scope.
