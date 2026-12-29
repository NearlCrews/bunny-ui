# Shared Meshtastic protocol

`bunnyui_meshtastic` owns the single production protobuf namespace, configured-channel interoperability, metadata whitelist, packet normalization, and observation-only direct `RadioSession`. It has no transport, persistence, administration, or RF transmit interface. MQTT topic/envelope validation remains in the MQTT plugin. Its existing public `decode` API and generated imports remain compatible through imports of the shared definitions, without a second protobuf descriptor registration.

## Reproducible schema

The vendored protobuf input is unchanged Meshtastic `v2.8.3`, commit `62b09edf40711fd7bd17804b2fa62ba327fcea60`. Its checksums and upstream license are retained in `vendor/protobufs/`. Generated code and type stubs live in `bunnyui_meshtastic/generated/`; MQTT generated files are compatibility imports. Generation verifies every input checksum before invoking the pinned compiler.

The checksummed upstream README also describes packages and tools in the [upstream source tree](https://github.com/meshtastic/protobufs/tree/62b09edf40711fd7bd17804b2fa62ba327fcea60).

```sh
uv run --locked python scripts/generate_meshtastic.py --check
uv run --locked pytest backend/tests/direct/test_session.py backend/tests/mqtt/test_decoder.py -q
```

The shared codec preserves MQTT decode states, explicit RSSI zero versus absence, metadata bounds, configured-key behavior, and ciphertext privacy. It returns no message, administration, configuration, or proxy bodies. Configured-channel decoding uses the established cryptography library and the existing explicit keys; no implicit defaults or key discovery are added.

## Direct session API

```python
session = RadioSession(expected_node_id="!aabbccdd")
request = session.start()  # Raw ToRadio.want_config_id, transport adds framing.
observations = session.consume(raw_from_radio, received_at_utc)
keepalive = session.heartbeat()  # Local nonce zero only.
probe = session.probe()  # After ready, at most one pending local config request.
```

`ready`, `node_id`, and `firmware` expose validated source metadata. `pending_probe`, `liveness_sequence`, and `last_liveness_at` allow the runtime to require a fresh end-to-end radio response, including behind a TCP gateway whose Bluetooth backend has failed. Only a matching fresh configuration nonce after its own expected identity and supported firmware preamble advances liveness. A stale completion clears pending preamble evidence and channel mappings. Ordinary traffic, unrelated queue statuses, and old completions cannot refresh it. The runtime owns deadlines, pacing, reconnect, and contention handling.

A periodic probe deliberately repeats a local configuration read. It does not request an RF packet, set time, change settings, publish through an MQTT proxy, or administer a node. Configuration data is discarded while decoding; only channel names and source identity/version are retained. The probe is not an authentication protocol and assumes the explicitly configured gateway forwards the radio protocol honestly.

Raw frames are limited to 512 bytes, each pending configuration to 16,384 frames and 8 MiB, and each catalog to 10,000 node records. Channel names are bounded to eight slots. Preidentity packets are discarded without buffering. `SessionError.code` and `last_reason` contain finite diagnostic codes. No raw frame or credential-bearing configuration is stored on the session.

## Reading only the identity

`identify.py` reads who a radio is, and nothing else. It asks for the configuration with the nonce 69420, which leaves out the list of nodes, and it stops after the ID, the radio's own name, and the version of the firmware. The request is local to the radio and does not transmit. It is not a verified session: the collector still does the whole handshake with the ID that was read.

## Cache and reception evidence

Configuration completion does not imply that the cache has finished. Pinned firmware interleaves synthetic cached position, device telemetry, environmental telemetry, and status packets with ordinary traffic after completion. Every `NodeInfo` is a cache snapshot, including bundled position and device metrics. Packets received during a pending configuration or probe are also conservative cache records.

For the 2.8 profile, a reported live reception requires explicit RSSI presence, a receive timestamp at or after both this connection's first frame and its last verified completion, a receive age of at most 30 seconds, no timestamp more than five minutes in the future, and explicit LoRa transport. A present zero RSSI remains zero on a qualifying reception. Missing or old evidence remains cached, with unavailable current signal values. Synthetic replay IDs matching the pinned function remain cached even if a zero RSSI is supplied. Cached positions retain `device_cache` origin; they cannot become new RF link evidence. Packets from the local radio itself are never RF receptions, even with RF-shaped fields. A fresh, post-handshake decoded local report can update telemetry, position, or reported Neighbor Info as `local_report`, without counting as RF traffic or an outer-signal sample. Synthetic replay IDs are checked first and retain cache status. A `via_mqtt` marker remains available for the normal observation model to exclude IP-origin links.

Later 2.x firmware can complete identity and version validation, but its packets remain cached with `firmware_cache_semantics_unverified` until its cache profile is supported. Protocol-major changes fail validation. These conservative rules can exclude genuine receptions when the radio clock or signal provenance is unavailable. A genuinely recent buffered packet can still satisfy these reported fields through an untrusted gateway. These rules do not provide authenticated freshness, signature verification, or physical-device acceptance.

Unchanged normalized cache fields are suppressed within bounded per-node/field digests. `acknowledge_cache(observation)` is called only after durable admission; initial-buffer, queue, spool, and quarantine losses never acknowledge metadata. Dropped cache remains eligible for later probes. The digest retains normalized public metadata only, with no raw configuration or bodies. Probe demotions, untrusted reported times, and suppression counts are separate diagnostics, not RF-loss measurements.

## Pinned evidence

Primary sources were checked December 23, 2026, including current documentation through Context7 and the immutable firmware commit recorded in [firmware-provenance.json](firmware-provenance.json).

- [`PhoneAPI.cpp`](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/PhoneAPI.cpp) defines local configuration reads, interleaved replay, the synthetic ID function, and heartbeat behavior.
- [`PhoneAPI.h`](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/mesh/PhoneAPI.h) fixes the maximum raw protobuf at 512 bytes.
- **Heartbeat nonce zero** requests a local queue-status response, which has no correlation token. The firmware's heartbeat flag is global, so queue status alone is not end-to-end liveness proof. **Nonce one is forbidden:** it requests an RF NodeInfo broadcast.
- `fixtures/firmware-2.8.3-normal.bin` is the existing sanitized capture from an isolated official firmware simulator, copied with its capture manifest and checksum. It proves the 46-frame normal handshake. It contains one synthetic node and does not prove post-handshake cache replay or physical transport behavior.
- `fixtures/replay-ids.json` contains authored inputs and outputs from compiling the pinned upstream `makeReplayPacketId` function. It is independent arithmetic evidence, not a recorded cache or RF packet. To reproduce, fetch the immutable public `PhoneAPI.cpp` above, then run `uv run --locked python plugins/meshtastic/fixtures/verify_replay_ids.py --source /path/to/PhoneAPI.cpp`. The verifier checks its checksum before compiling.

No physical source, saved radio configuration, or operational gateway was accessed. Real source selection and handoff remain a separate acceptance step.
