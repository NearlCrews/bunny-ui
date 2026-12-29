# Meshtastic MQTT observation decoder

The pure public entry point is
`decode(message: BrokerMessage, keys: tuple[ChannelKey, ...] = ()) -> DecodeResult`,
exported by `bunnyui_meshtastic_mqtt`. It performs no networking, persistence,
key lookup, node management, or transmission. The plugin exports the
configured-source provider `MANIFEST` (`kind="configured_source_provider"`,
`source_kind="mqtt"`, `lifecycle=("run",)`, and capabilities `observe` and
`validate_connection`) along with `CONFIGURATION_SCHEMA`, a JSON Schema for
public `MqttSettings` fields that excludes separately managed write-only broker
credentials and channel keys. Transport supervision and projector admission are
separate.

## Input and output boundary

Accept a binary Meshtastic `ServiceEnvelope`, with matching envelope and topic
channel/gateway fields on `<root>/2/e/<channel>/!<eight hex digits>`. The configured
root can be nested. Map reports use the pinned firmware's `<root>/2/map/` topic,
with gateway identity in the envelope rather than a topic suffix. JSON topics,
wildcards, malformed gateways, contradictory headers, and invalid timestamps are
rejected. Topic agreement records a publisher claim, never authenticated identity.

Output is a typed metadata whitelist: packet headers and fingerprints, node names
and public-key claims, position fixes and their times, map-report names/firmware
and opted-in positions, selected SI telemetry, neighbor reports, and traceroute
paths. Text, admin, configuration, private keys, MAC addresses, unknown fields,
and unrecognized payload bodies are not returned. Fingerprints are SHA-256
values for projector replay comparison, not sender authentication. Every delivery
is returned independently; only the projector deduplicates logical traffic.

Ciphertext is returned only for opaque `encrypted_no_matching_key` and
`encrypted_to_other_node` observations. The source storage layer applies the same
restriction independently. No raw envelope or plaintext is retained by this decoder.

When a configured key yields a candidate, the decoder validates the outer `Data`
message and its port first, and then the application metadata:

| Candidate | Decode state | Fingerprint | Ciphertext | Reason |
| --- | --- | --- | --- | --- |
| Invalid outer `Data`, or an inadmissible port | `encrypted_no_matching_key` | Ciphertext | Returned | `invalid_decrypted_data` |
| Valid outer `Data` with invalid application metadata | `decoding_failed` | Ciphertext | Discarded | The metadata reason, such as `invalid_metadata_payload` |
| Valid outer `Data` and metadata | `decrypted_by_hoptrellis` | Decoded payload | Discarded | None |

Neither rejected candidate returns a port, key ID, decoded fingerprint, or partial
metadata. An invalid configured key, ambiguous configured keys, and a failed
authentication tag are `decoding_failed` without ciphertext.

Retention has a limit. In the second case the configured key might open the body,
so its ciphertext is discarded, and a key added later cannot recover that packet.
Keeping ciphertext after every failed candidate was considered and rejected,
because it would store private bodies that a configured key can open. Message-body
storage, with its channel settings and permissions, belongs to milestone 5b.

`live`, `retained`, and `map_report` ingest classes are explicit. Retained delivery
and map-report notes remain visible, and map reports never claim RF traffic.
Host `received_at` remains authoritative. Optional gateway `rx_time` is preserved
as `reported_at`, including an explicit epoch-zero value. Its state is `absent`,
`before_2020`, `future` (more than five minutes after arrival), or `plausible`;
none of these labels authenticates the gateway clock. `payload_bytes` counts the
application payload after decoding, otherwise opaque encrypted bytes, which can
include wire-envelope and tag overhead. It is not an RF airtime estimate.

Gateway-provided RSSI uses optional presence, preserving zero versus missing.
The pinned schema gives SNR implicit presence, so absent versus zero cannot be
recovered reliably; a zero value is retained with an explicit presence caveat.
Neighbor-report SNR remains separate from outer packet SNR. Zero-neighbor values
carry a requirement for corroborating RF evidence, and the placeholder node-zero
entry is omitted. No link is manufactured by the decoder.

Traceroute signal values are divided by four. The unknown signal sentinel and
zero signal on an MQTT-crossed path become unknown. Mismatched signal/path array
lengths produce unassigned signal arrays. Forward and return paths remain
separate, and the unknown-relay sentinel is preserved for the projector to skip.

## Configured channel interoperability

The decoder accepts canonical 16-byte or 32-byte configured keys only, with an
explicit `aes_ctr` or `aes_ccm` mode. It never searches defaults, recovers keys,
attempts PKI decryption, or switches modes after failure. Channel names are
case-sensitive and must match the published name. Multiple configured candidates
for the same routing discriminator are rejected rather than guessed.

The pinned firmware's `initNonce` serializes the packet ID as eight little-endian
bytes, sender as four little-endian bytes, then four zero bytes. CTR uses the
established `Cipher(AES, CTR)` interface. CCM uses the established `AESCCM` class:
the first 13 nonce bytes, a 12-byte appended tag, and associated data consisting
of sender and destination as four little-endian bytes each. The channel routing
discriminator XORs the channel-name bytes and canonical key bytes; CCM adds the
firmware's `0xAE` discriminator. This routing byte does not establish identity.
Both channel modes retain the unverified `channel_encrypted` authenticity class.

Explicit short PSK aliases and firmware zero-padding conventions belong to owner
configuration canonicalization before sealing, not this decoder. An absent key
never silently selects the public default. The published conventions were checked
in `Channels.cpp::getKey` and supplied to the configuration implementation.

## Resource limits

The input envelope is at most 4,096 bytes; encrypted payloads are at most 256 bytes,
and decoded application payloads at most 1,024 bytes. Topics are at most 512 UTF-8
bytes, channel names 32 bytes, configured keys 64, and key identifiers 120
characters. User names and map names both allow the legacy 39-byte maximum, short
names four bytes, and firmware strings 64 bytes. Public keys must be empty
or exactly 32 bytes. Coordinates and precision are range checked, nonfinite
signals/telemetry are rejected, neighbor lists are bounded to 64 entries, and
traceroute arrays to 32 values. Malformed metadata can retain its observable
header with `decoding_failed`; its body and derived metadata are discarded. If the
packet arrived encrypted, its ciphertext is discarded too, and its fingerprint and
`payload_bytes` describe the ciphertext.

Direct radios and MQTT share one port rule. Every port named in the pinned schema
except `UNKNOWN_APP`, and every private port from 256 through 511, is admissible.

## Schemas, provenance, and reproduction

Production packet/schema implementation lives in the [shared Meshtastic package](../meshtastic/README.md). Existing `bunnyui_meshtastic_mqtt.generated.meshtastic` imports remain compatibility exports of that single schema namespace.
They never import experimental packages. `NODEINFO_APP` carries the upstream
`User` message, rather than a radio-handshake `NodeInfo` snapshot. The shared package owns copied, unchanged
upstream protobuf v2.8.3 inputs at commit
`62b09edf40711fd7bd17804b2fa62ba327fcea60`, with every input checksum in
`../meshtastic/vendor/protobufs/provenance.json`. The upstream GPL-3.0 license is included at
`../meshtastic/vendor/protobufs/LICENSE`. Generated modules and stubs preserve upstream headers;
only Python import/module namespaces are adjusted. The generated directory also
contains the upstream license and input provenance for packaged distributions.

From the repository root:

```sh
uv run --locked python scripts/generate_meshtastic.py
uv run --locked python scripts/generate_meshtastic.py --check
uv run --locked python plugins/meshtastic_mqtt/fixtures/verify_openssl.py
uv run --locked pytest backend/tests/mqtt/test_decoder.py -q
```

Generation verifies pinned checksums before invoking the existing pinned
`grpcio-tools` generator. `--check` compares regenerated files in a temporary
directory. Tests use a fictional NodeInfo packet encrypted independently by the
OpenSSL CLI, with the expected bytes committed in `fixtures/openssl-ctr.json`.
The verification script reproduces that ciphertext without calling the decoder.
Configured CCM interoperability and tag rejection are tested with the established
library against the pinned firmware's packet layout. This is not a claim that a
physical-radio CCM capture was obtained; no production source was accessed.

Research checked December 23, 2026. Firmware behavior is pinned at
`65961e2cd524f1746e855357c1991a9d3f639892`; source checksums are recorded in
`firmware-provenance.json`. Context7 supplied cryptography 51.0.1 documentation
and current protobuf documentation because protobuf 7.37.1 was not indexed.

- [Firmware channel nonce and cipher interfaces](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/CryptoEngine.cpp).
- [Firmware CCM tag size](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/CryptoEngine.h).
- [Firmware CCM nonce sizing](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/aes-ccm.cpp).
- [Channel hash and explicit key conventions](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/Channels.cpp).
- [MQTT envelope and map topics](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mqtt/MQTT.cpp).
- [Pinned firmware interoperability tests](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/test/test_crypto/test_main.cpp).
- [Power telemetry current units](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/modules/Telemetry/PowerTelemetry.cpp).
- [Cryptography symmetric cipher API](https://github.com/pyca/cryptography/blob/51.0.1/docs/hazmat/primitives/symmetric-encryption.rst).
- [Cryptography AEAD API](https://github.com/pyca/cryptography/blob/51.0.1/docs/hazmat/primitives/aead.rst).
- [Protobuf field presence](https://protobuf.dev/reference/python/python-generated/).


Decoder-focused verification on December 23, 2026: 37 tests passed in 0.12 seconds.
Scoped Ruff and strict Pyright checks passed, regenerated schema comparison
passed, and the independent OpenSSL fixture verification passed. Integration
with transport, durable admission, and the supported application API is verified
separately by those components.
