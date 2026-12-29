# Milestone 0 protocol results

Verified on December 23, 2026, on Linux with Python 3.14.10. No physical radio,
production broker, existing virtual node, tailnet, or MeshMonitor data was used.

## Result

Use native bounded serial/TCP framing with Python code generated from the pinned
upstream 2.8.3 definitions. Keep Meshtastic Python 2.7.11 as an isolated client
compatibility probe rather than the source decoding layer. Bluetooth still needs
its own transport compatibility work.

## Recorded evidence

| Check | Evidence | Result |
| --- | --- | --- |
| Real firmware simulator | [Independent recipe](../firmware-simulator/README.md), official Linux image by immutable digest, firmware commit `65961e2cd524f1746e855357c1991a9d3f639892` | Reported firmware `2.8.3.65961e2`, with no radio hardware |
| Normal handshake | [Sanitized wire](fixtures/firmware-2.8.3-normal.bin), [provenance](fixtures/firmware-2.8.3-normal.json) | 46 frames, 1,080 sanitized bytes, 3 redacted frames |
| Config-only nonce 69420 | [Sanitized wire](fixtures/firmware-2.8.3-config-only.bin), [provenance](fixtures/firmware-2.8.3-config-only.json) | 46 frames, 1,078 sanitized bytes, own node remains in preamble |
| Nodes-only nonce 69421 | [Sanitized wire](fixtures/firmware-2.8.3-nodes-only.bin), [provenance](fixtures/firmware-2.8.3-nodes-only.json) | Own node and matching completion, 2 frames, 106 bytes |
| Native replay | [Golden comparison tests](tests/test_firmware_capture.py) | Normal and config-only replay match their sanitized source bytes exactly; nodes-only matches a projection of the captured normal snapshot |
| Real SDK client handshake | [Loopback result](fixtures/sdk-loopback-result.json), [probe](scripts/sdk_loopback.py) | SDK 2.7.11 completes handshake, reads 1 node and 8 channels, accepts an empty private key, receives heartbeat response, and emits no stderr |
| SDK raw-frame viability | [Pinned source inspection](fixtures/sdk-source-inspection.json) | Raw bytes reach private `_handleFromRadio`, then bundled protobuf parsing and dictionary conversion; no supported public raw-frame extension found |
| RSSI presence | [Independent literal wire test](tests/test_snapshot.py) and SDK probe | Native 2.8 preserves missing versus explicit zero RSSI/time. SDK 2.7.11 RSSI descriptor lacks presence |
| Generation | [Generator](scripts/generate.py), [upstream checksums](vendor/protobufs/provenance.json) | 13 transitive client schema modules, 13 stubs, and 2 package markers reproduce byte-for-byte on a second run |
| Sensitive-field policy | [Descriptor-driven guard](tests/test_snapshot.py) | Every sensitive handshake field requires a populated sentinel and verified redaction; only `ChannelSettings.psk` is explicitly retained, including the mesh-beacon channel settings |
| Notification privacy | [Two-session tests](tests/test_sessions.py) | Present `reply_id` routes only to its known origin; absent IDs broadcast; explicit zero and unknown IDs are dropped |
| Checks | Root locked tools | 26 protocol tests passed; Ruff clean; strict Pyright reported 0 errors |

The simulator capture is independent of our frame encoder, fixture builder, and
session implementation. It exposed two corrections to the initial source-only
expectations: `config.device_ui` is emitted, and `ambient_lighting` comes before
`detection_sensor`. The tests now guard the observed sequence.

The simulator has one synthetic node, so its normal and config-only captures
cannot demonstrate removal of other nodes. A separate two-node synthetic fixture
covers that branch. File manifests have five entries in this simulator image;
that count is a fixture observation, not a wire protocol constant.

Raw captures remain ignored in the local cache. The checked-in copies remove
private and administration keys, Wi-Fi and MQTT passwords, Bluetooth pairing PINs,
and both device-UI lock PIN representations. They override client proxy to false,
drop unknown fields, and use deterministic protobuf serialization.
Per-frame field paths and byte deltas document actual applied changes, including
the zero-change nodes-only capture. Original raw capture hashes and immutable
image provenance are recorded without including secret values. Channel keys are intentionally retained, as required by
the virtual-client contract; this isolated simulator uses a public default key.

## Limits

This passes the milestone 0 handshake compatibility question for the pinned
Python client and fixture. It does not pass all milestone 5a acceptance criteria.
No Android/iOS application was run, so private-key corruption warnings in those
apps remain unverified. No real Bluetooth, source reconnect, client backpressure,
permission system, durable command coordinator, or hardware transmit path exists.
Administration reads/time settings are conservatively rejected in the spike.
No encryption, decryption, signature verification, or cryptographic algorithms
were implemented.

The upstream protobuf repository includes GPLv3 licensing. Its full license,
source, and provenance are preserved. Product licensing must account for these
vendored/generated definitions before distribution.
