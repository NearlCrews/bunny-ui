# Meshtastic compatibility experiment

This isolated milestone 0 experiment has no production radio, MQTT connection,
MeshMonitor dependency, Tailscale publication, or transmit path. It evaluates
serial/TCP framing, pinned 2.8 protobufs, snapshot redaction, and virtual-client
handshakes against synthetic data and, when available, the independent firmware
simulator capture. It is not the milestone 5a session server.

## Reproduce

Run from the repository root after the root dependency lock has been resolved:

```sh
uv sync --locked --group protocol --group dev
uv run --locked --group protocol python experiments/protocol/scripts/generate.py
uv run --locked --group protocol --group dev pytest experiments/protocol/tests
uv lock --check --project experiments/protocol/sdk_probe
PYTHONPATH=experiments/protocol/src uv run --locked --group protocol python experiments/protocol/scripts/sdk_loopback.py
```

The last command starts a loopback-only fake radio on an ephemeral port and runs
Meshtastic Python 2.7.11 in its own locked environment as a real TCP client. The
client never connects to an existing endpoint. Native 2.8 protobufs and the SDK's
bundled protobufs must not be imported in the same interpreter: they share
upstream descriptor names even though generated Python modules are namespaced.

Only the transitive client wire schema dependencies are generated; firmware-only
`deviceonly.proto` requires nanopb and is outside this client spike. The generated
`.py` and `.pyi` files are committed experiment inputs for checks.
Regeneration first verifies every upstream source checksum. Compiler and runtime
versions are pinned by the root lock: `grpcio-tools==1.86.1` and
`protobuf==7.37.1`. Namespaced imports are the only generated-source rewrite.
Do not hand-edit the generated files. Verify reproducibility by regenerating and
comparing file hashes.

## Evidence and recommendation

The source inputs are all upstream `.proto` files from
[Meshtastic protobufs v2.8.3](https://github.com/meshtastic/protobufs/tree/62b09edf40711fd7bd17804b2fa62ba327fcea60),
commit `62b09edf40711fd7bd17804b2fa62ba327fcea60`. Original source, license,
and per-file SHA-256 hashes are preserved in [vendor/protobufs](vendor/protobufs).
Generated code has the same upstream definitions and license obligations.

The independent [firmware experiment](../firmware-simulator/README.md) pins
firmware `v2.8.3.65961e2` and extracts the expected handshake sequence directly
from its immutable `PhoneAPI.cpp`. Its source-derived manifest is independent of
this experiment's fixture builder; it is not itself a firmware recording. The
synthetic fixture deliberately has eight channel slots, two fictional nodes,
known secret sentinels, and all ordinary module sections. Actual sanitized simulator captures are also
checked in, with golden replay tests and independently recorded provenance.
Optional build sections
and file manifests are not evidence of what every radio emits.

Meshtastic Python's released SDK is still 2.7.11 as checked against PyPI on
December 23, 2026. Its stream reader passes bytes directly to a private
`_handleFromRadio` method. That method parses with bundled definitions and then
converts to dictionaries. No documented supported raw-frame extension was found.
A subclass could override that private method, but would retain the SDK's thread,
reconnect, transport, and bundled-schema coupling. That is not a stable public
adapter interface. The narrow recommendation is to use BunnyUI framing with
pinned upstream 2.8 types for serial/TCP, keeping the official SDK as an independent
client compatibility probe. This does not decide the Bluetooth implementation.

The 2.8 literal golden bytes prove that missing RSSI differs from an explicitly
present zero RSSI, and likewise for receive time. They bypass our serializer so a
paired encoder/decoder bug cannot make the assertion circular. The framing
literals likewise bypass the framing encoder. Runtime SDK results and simulator
comparison results belong in [results.md](results.md).

Documentation used before implementation:
[Python protobuf generation and presence](https://protobuf.dev/reference/python/python-generated/),
[compiler invocation](https://protobuf.dev/getting-started/pythontutorial/),
and [Meshtastic stream source](https://github.com/meshtastic/python/blob/2.7.11/meshtastic/stream_interface.py).
Context7 returned these primary references and SDK internals; exact pinned source
and registry metadata were then checked directly.

## Boundaries and remaining work

- Framing retains at most 516 bytes, rejects zero/oversized lengths, resynchronizes,
  and closes after a configured lifetime error budget. The caller must bound
  chunk size, delivery batches, and idle time at the transport boundary.
- Snapshot replay keeps firmware order, echoes each client's nonce, implements
  the two special nonces, and never invokes a source handshake callback.
- Client replay removes private keys, administration keys, Wi-Fi passwords, MQTT
  passwords, Bluetooth pairing PINs, device-UI lock PINs, and unknown fields. It
  disables the client proxy flag. Channel keys
  intentionally remain visible. Administration responses are never broadcast.
- The snapshot is stored only as redacted immutable bytes. Future authorized
  administration needs a separate protected source state and merge policy.
- All administration requests, including reads and time setting, are rejected in
  this spike. Configuration-read emulation, ignored clock setting, temporary
  administration, and secret-preserving writes remain milestone 5a work.
- Text and empty diagnostic requests enter a fake queue only. There is no real
  transmission, durability, pacing, routing policy, or airtime calculation here.
- A bounded, expiring origin map preserves client-chosen nonzero IDs, coordinates
  assigned IDs, rejects collisions, and limits replies to their originating
  session, including notifications with an explicitly present reply ID. Unknown
  reply IDs, including an explicitly present zero, are not broadcast. A bounded
  echo window prevents repeat delivery. This is a small
  fixture model, not the domain's durable logical-packet deduplication service.
- Passive snapshot replay continues with command storage unavailable; sends fail
  closed. A disconnected source refuses a new handshake instead of presenting
  stale state as live. A client-visible disconnect/recovery protocol remains
  unresolved and must be tested with supported applications.
- Mobile-app key warnings, actual Bluetooth transport, reconnect recovery,
  bounded per-client queues, slow readers, and hardware behavior remain untested.
  Passing this fixture must never be reported as full virtual-node acceptance.
- Production source adapters still need an explicit outbound packet-field
  allowlist, a serial-console noise policy separate from the fixture framing
  lifetime error budget, and lifecycle tests for shutdown and reconnect races.
