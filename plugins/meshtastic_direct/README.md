# Direct Meshtastic transports

This Linux plugin carries opaque Meshtastic protobuf values over serial, TCP,
and Bluetooth. Session validation, cache classification, end-to-end radio probes,
durable ingestion, and reconnect scheduling belong to the runtime and protocol
layers. It never decodes or stores radio frames. It exports the
configured-source provider `MANIFEST` (`kind="configured_source_provider"`,
`source_kind="direct"`, `lifecycle=("run",)`, and capabilities `observe` and `diagnostics`, without
an independent connection-check capability) along with `CONFIGURATION_SCHEMA`,
a JSON Schema for public `DirectSettings` fields that excludes host device
allowlists and separately managed secrets.

The provider declares both `observe:read` and `radio:command`. Diagnostics use the
source owner's existing connection and the shared durable queue. This declaration
does not enable transmission: the global pause, caller permissions, verified radio
profile, selected channel, pacing, and ownership fences still apply. The observation
MQTT provider remains subscribe-only.

`open_link(DirectSettings)` is an async context manager yielding a `RadioLink`.
`read()` returns one raw FromRadio value, `write(bytes)` sends one raw ToRadio
value, and `close()` performs bounded, idempotent cleanup. Closing the context
closes its link. Each operation uses `operation_timeout_seconds`; cancellation
propagates. Reconnect creates a new link and framing decoder.

## Quiet links and weak Bluetooth

`read_timeout` means no complete value arrived within the operation deadline.
It preserves the connection and any partial stream frame. A quiet mesh, an open
TCP listener, a successful TCP write, or a Bluetooth notification does not prove
that the physical radio is available. The session supervisor must verify a
correlated radio response and enforce its own overall handshake and probe
deadlines. This matters for a TCP gateway whose listener survives loss of its
Bluetooth backend.

Bluetooth FromNum notifications only wake the reader. Empty FromRadio values
mean an empty queue, so the reader waits instead of reporting EOF. A 500 ms
fallback poll recovers missed notifications. Reads and writes serialize GATT
access, and parallel callers cannot overlap queue reads. Disconnect callbacks
wake an idle reader. GATT calls, connect, notification setup, and disconnect have
deadlines. One complete ToRadio value is written with response enabled. The
plugin never guesses an MTU or splits a protobuf into unrelated writes.

The immutable `link.health` snapshot contains `slow_operations`, `timeouts`, and
`last_operation_seconds`. Slow operations use a threshold of one second, or half
the operation deadline if smaller. Empty-queue waiting does not increment slow
operations. These counters describe the transport, not radio RSSI or LoRa link
quality. A stalled write invalidates the link because its delivery is uncertain.

The optional `ble_client_factory` argument injects a client for deterministic
tests. Its async factory receives the explicit address and a disconnect callback.
The client supplies `is_connected`, `connect`, `disconnect`, `start_notify`,
`read_gatt_char`, and `write_gatt_char`. No test invokes a Bluetooth adapter.

## Explicit Linux endpoints

Bluetooth uses the system bus to query BlueZ's existing Device1 registry. It
selects exactly the configured address, passes its existing device details to
Bleak, and disables pairing. It never starts discovery. An unknown address or
one present on multiple adapters fails with `ble_device_unavailable`. Provision
the intended device in the operating system before enabling the source. An
already connected device fails with `ble_device_in_use` by default, before any
client is created. The optional `ble_recovery_allowed` callback permits one
bounded recovery disconnect for a paired device explicitly reserved by host
policy. It must check current admission and stop state. The disconnect targets
the exact path and unique BlueZ daemon from the initial read. Fresh properties
must confirm the same device is disconnected before client creation; rejected
or unconfirmed recovery fails with `ble_recovery_failed`. The callback is not
proof of connection ownership, and other applications must not use reserved
devices. The runtime supplies this authority, never source settings. Unknown connection state
fails with `ble_device_unavailable`. Pairing must be confirmed by BlueZ;
explicitly false or absent pairing state fails with `ble_pairing_required`.
Pair the device before enabling collection, with the guided steps of the
interface or with the tools of the operating system. The deployment's optional
D-Bus access remains separate from source configuration.

Serial uses a small POSIX descriptor module with an exclusive advisory lock.
It selects raw 8N1 mode without modem-line ioctls, a reset, a break, or an input
flush. Hang-up-on-close remains disabled on the tty after close so later opens
do not inherit a requested line drop. Drivers can still move DTR or RTS on open;
whether a board resets requires a physical check on that device.
The serial decoder permits up to 65,536 consecutive resynchronization errors,
accommodating boot console output even after a false frame marker. TCP retains
its 4,096-error startup budget and 64 consecutive errors after synchronization.
Neither buffers unbounded console output. Protobuf validation and the handshake
deadline still apply to apparent frames found within console data.
Descriptor readiness drives cancellable reads and writes. Opening runs outside
the event loop; cancellation closes a descriptor that completes opening late.
The open deadline bounds the caller, but Python cannot forcibly interrupt an
operating system call stuck inside a kernel driver. Actual serial paths are
gated by the deployment allowlist, outside this module.

TCP connects to the configured host and port. It is unencrypted, intended for
an authorized private LAN or Tailscale path. Serial and TCP use the Meshtastic
`94 c3` prefix, a two-byte big-endian size, and one to 512 payload bytes. A bounded
decoder preserves partial frames across idle timeouts and rejects truncated EOF.
TCP startup noise has a bounded 4096-error resynchronization allowance.
After its first frame, 64 consecutive framing errors require reconnect; each
complete frame resets that consecutive budget. The diagnostic error count
remains cumulative. Payload bytes remain opaque, including embedded
prefix bytes. Stream EOF is `disconnected`, not an empty radio queue.

Failures expose only the finite [ErrorCode vocabulary](bunnyui_meshtastic_direct/transport.py),
with backend exception text suppressed. An operation's own deadline produces a
timeout code; a backend or kernel timeout produces a failed-operation code.
Cleanup suppresses finite
`close_failed` and `close_timeout` errors after recording its health result.
Cleanup waits at most two seconds, even when the configured operation deadline
is longer. A blocked kernel close can outlive that wait in its worker thread;
source and radio locks remain held until process exit. The collector cancels pending connect
and write operations when stopped so ordinary shutdown can release its link
before the supervisor's forced termination deadline.

## Reproducible verification

From the project root after the normal locked dependency sync:

```sh
uv run --locked pytest backend/tests/direct -m "not integration"
uv run --locked ruff check plugins/meshtastic_direct backend/tests/direct
uv run --locked pyright plugins/meshtastic_direct backend/tests/direct
```

The suite uses fictional GATT values, loopback TCP servers, and newly created
pseudo terminals. The crash-recovery test also starts its own private
`dbus-daemon`; it explicitly skips when that executable is absent and never
uses the host system bus. It exercises fragmentation, retained partial frames, gateway
backend absence and reappearance, missed and delayed notifications, stalled
operations, cancellation, bounded cleanup, cached-device resolution, and whole
BLE writes. It does not establish physical radio or operating system Bluetooth
acceptance.

## Researched inputs

Verified on December 23, 2026, through Context7, official documentation, tagged
source, and PyPI metadata. The active adapter uses Bleak 3.1.0 and
dbus-fast 5.2.0. Context7 served dbus-fast 4.0.5 for the initial 4.0.0 query;
the final API lookup used 5.2.0.

- [Bleak client API](https://bleak.readthedocs.io/en/latest/api/client.html),
  including address-string discovery and explicit write response behavior.
- [Bleak 3.1.0 BlueZ implementation](https://github.com/hbldh/bleak/blob/v3.1.0/bleak/backends/bluezdbus/client.py),
  including the existing BLEDevice path that avoids discovery.
- [D-Bus ObjectManager API](https://dbus.freedesktop.org/doc/dbus-specification.html#standard-interfaces-objectmanager)
  and [BlueZ Device API](https://github.com/bluez/bluez/blob/master/doc/org.bluez.Device.rst).
- [dbus-fast 5.2.0 low-level API](https://github.com/bluetooth-devices/dbus-fast/blob/v5.2.0/docs/source/low-level-interface/index.rst).
- [pyserial API](https://pyserial.readthedocs.io/en/latest/pyserial_api.html)
  and [3.5 POSIX source](https://github.com/pyserial/pyserial/blob/v3.5/serial/serialposix.py),
  evaluated before physical the gateway radio checks selected the raw POSIX opener.
- [Python 3.14 raw tty setup](https://docs.python.org/3.14/library/tty.html)
  and [termios operations](https://docs.python.org/3.14/library/termios.html).
- [Meshtastic Python 2.7.8 Bluetooth UUIDs and queue reads](https://github.com/meshtastic/python/blob/2.7.8/meshtastic/ble_interface.py)
  and [stream framing](https://github.com/meshtastic/python/blob/2.7.8/meshtastic/stream_interface.py).
