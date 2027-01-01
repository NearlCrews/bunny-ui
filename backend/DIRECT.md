# Direct Meshtastic observation

The current adapter collects Meshtastic metadata through an explicit serial,
Bluetooth, or TCP connection. It shares protocol definitions, normalized
observations, durable ingestion, history, and workspace queries with MQTT.
Observation collection generates local configuration-read requests. Optional
[manual diagnostics](COMMANDS.md) use that collector's existing verified
connection and a separately authorized durable queue. The firmware MQTT client
proxy is another explicit source opt-in. Rules send through the same queue.
An administrator can also [change a few settings](COMMANDS.md) of a tested
radio, and the phone app can use the radio through a
[virtual node](VIRTUAL_NODES.md), on this computer's network or over Tailscale.

## Configure and enable

The [guided steps](../docs/design/features/adding-a-radio.md) at `/sources/add`
search for a radio, check it, and save it enabled. The rest of this section is
about `Set up by hand` under `Connections`. Its forms have every setting and search for
nothing.

Use an empty profile and open `Set up by hand`, `Meshtastic radio`. Choose or create a mesh, choose
the transport, specify its endpoint and expected native node ID, and save the
source disabled. Saving does not scan, pair, or open the endpoint. The API's
`enabled` default is false, and this form saves new sources disabled.
Enable the saved revision only after arranging exclusive ownership of the
intended radio or gateway connection. Synthetic profiles reject enablement.

The supported routes, relative to `/api/v1`, are:

| Route | Behavior |
| --- | --- |
| `GET /direct/sources` | Read administrative settings and collection health |
| `POST /direct/sources` | Save a source and return its queued projection receipt |
| `PUT /direct/sources/{id}` | Replace the current saved revision |
| `GET /workspace`, `GET /snapshot`, `GET /events` | Read unified evidence and resume changes |

Direct inventory and mutations require `admin`. Editing a source with enabled
command-radio or firmware-proxy settings additionally requires `radio:command`,
including disabling those settings. New sources leave these capabilities off.
Mutations require a UUID
`Idempotency-Key`; updates also require the saved revision. A `202` receipt
confirms queued configuration work, not a verified radio connection. There is
no separate direct-source connection-check route, because another session
could compete with the collector. The routes under `/radio-setup` check a radio
that no enabled source uses, before a source for it exists. Shared observation reads require
`observe:read`. Generated OpenAPI and SDK contracts define the exact fields.

`expected_node_id` is an explicit `!1234abcd` identity, independent of the
endpoint's name. TCP defaults to port 4403. Serial defaults to 115200 baud;
9600, 38400, and 57600 are also accepted. The default ingress limit is 100
normalized observations per second, with a maximum of 1000. Transport operations
default to a 15-second deadline, configurable from two to 60 seconds. The
handshake and probe deadline defaults to 90 seconds, configurable from 15 to
300 seconds and never shorter than the operation deadline. A large catalog or slow
Bluetooth link may need a longer configured deadline. Physical Bluetooth acceptance
used 300 seconds; the 90-second attempt did not complete verification. This is
a measured source configuration, not a general range or throughput guarantee.

## Device access and ownership

Serial endpoints are container paths explicitly allowed by
`BUNNY_UI_SERIAL_DEVICES`, a comma-separated list, or links under
`/dev/serial/by-id` when `BUNNY_UI_DEVICE_ROOT` names a view of the host's
`/dev`. Such a link must lead to a USB serial port, which has the device number
166 or 188. The base deployment maps no devices. A device mapping or rule and
matching host permissions are also required.
Serial uses a nonblocking POSIX descriptor and an exclusive advisory lock. It
sets raw 8N1 mode without changing DTR or RTS, sending a break, or flushing
queued input. Hang-up-on-close remains disabled on that tty to avoid dropping
modem lines when collection stops. The kernel driver can still move lines on
open, so a device-specific reboot-counter check is required before claiming a
handoff preserves its running session.

Bluetooth additionally requires `BUNNY_UI_BLUETOOTH_ENABLED=true`, access to
the host system D-Bus socket, and appropriate BlueZ authorization. Only the
configured address is resolved from BlueZ's existing registry. A collector never
searches or pairs. The check of a radio that a person picked pairs it once, with
the code that the person enters. An unknown or ambiguous address, or unknown connection
state, fails with `ble_device_unavailable`. By default, an already connected
device fails with `ble_device_in_use` before creating a radio client. Explicitly
false or absent pairing state fails with `ble_pairing_required` for a free device.
Exclusive host ownership remains required during initial connection as well.

On ESP32 radios, enabled Wi-Fi prevents Bluetooth operation even when the saved
Bluetooth setting is enabled. Check the current network configuration before
selecting a physical Bluetooth test source. Disabling Wi-Fi and rebooting can
interrupt MQTT and TCP paths, so those changes need their own operational scope.
See the [upstream Bluetooth settings](https://meshtastic.org/docs/configuration/radio/bluetooth/).

An operator can reserve exact, already paired addresses using the host-only
`BUNNY_UI_BLUETOOTH_RESERVED_ADDRESSES` comma-separated allowlist. Its default is
empty. Source creation, source enablement, and `BUNNY_UI_BLUETOOTH_ENABLED=true`
do not grant this recovery authority. Reserving a device grants BunnyUI sole
operational use, including permission to disconnect an existing connection.
Other applications and separate BunnyUI deployments must not use that radio;
they may be disconnected. The reservation is application policy, not an
operating system ownership guarantee or a D-Bus permission sandbox.

For a reserved, paired, connected device, an admitted collector may issue one
`Device1.Disconnect` per connection attempt to its exact cached path and the
unique BlueZ daemon that reported it. A fresh registry read must confirm the
same daemon, address, path, pairing, and disconnected state before a new client
is created. Rejected or unconfirmed recovery reports `ble_recovery_failed` and
uses the existing reconnect backoff; timeout and cancellation remain bounded.
Other devices are untouched. No adapter reset, discovery, pairing, stale marker,
or claim of inferred ownership is involved. Unreserved connected devices remain
refused. Real radio and BlueZ recovery timing requires device-specific acceptance.

TCP uses the configured host and port without encryption. Use an authorized
private LAN or Tailscale path. BunnyUI does not create that gateway, tunnel,
or named endpoint. The expected radio identity guards against selecting the
wrong device; it is not cryptographic authentication of an unencrypted gateway.

The supervisor retains source, expected-radio, and normalized Bluetooth-address
file locks until process exit. Bluetooth address locks prevent sources with
different expected identities from reclaiming the same endpoint concurrently.
Enabled configurations cannot claim the same expected radio, Bluetooth address,
or exact serial path twice. Distinct serial aliases for one device still rely
on the descriptor lock. A saved
revision change fences old ingestion immediately, and replacement waits for
the prior process to exit. Loss of supervisor database ownership closes direct
sessions and suspends local radio requests until ownership returns. The
passive MQTT spooling exception does not apply to direct sessions.

Admission is a five-second monotonic lease renewed after a successful query on
the supervisor's ownership connection. Direct sessions also stop when that
lease expires, including during an unresponsive database operation or a pending
transport connection. Cleanup has a two-second transport cap. A forced process
termination remains the last resort if an operating system call cannot finish.

The [deployment guide](../deploy/README.md#device-access) describes the overlays
for radios, for one fixed serial device, and for Bluetooth. The fixture CLI
selects only the first, with `--radios`.
Moving an installed radio is a separate physical handoff requiring
identity verification, exclusive ownership, a protected backup, and an agreed
return procedure. Synthetic acceptance does not perform that handoff.

## Verification and intermittent gateways

Serial permits a bounded 65,536 consecutive-error console resynchronization budget,
including after a false frame marker in boot output. TCP keeps its smaller
framing budgets. If the initial request is lost during startup,
up to two idle operation timeouts may resend that same local configuration
request before identity or firmware metadata arrives. The nonce and overall
handshake deadline stay unchanged. An in-progress configuration dump is not
restarted, and TCP and Bluetooth do not use these startup retries.

Opening a socket starts `handshake`, not `connected`. A session requires the
expected node identity, supported firmware metadata, and a completion matching
the fresh local configuration nonce. Connected firmware must be Meshtastic 2.8
or later within the supported 2.x version format. An initial boot announcement
before identity clears partial channel metadata and keeps the original deadline.
Reboots after identity, identity changes,
unsupported firmware, and malformed or oversized handshakes close the session.

After verification, the collector requests another local configuration snapshot
60 seconds after the last matching completion. A new nonce and matching
identity/metadata preamble are required. The bounded probe deadline applies
even if unrelated packets continue arriving. These local reads never construct
`ToRadio.packet`, administration, configuration writes, MQTT proxy requests,
time-setting messages, or the nonce-one heartbeat that would trigger RF.
Requests, messages, changes of settings, and the optional firmware proxy use separate
bounded paths on the same owned connection; the [command guide](COMMANDS.md)
describes their transmission and delivery-evidence contracts.

A quiet mesh, an open TCP listener, a successful socket write, an uncorrelated
queue response, or a Bluetooth notification is not proof that the radio is
available. This distinction detects a Bluetooth-to-TCP gateway whose listener
survives loss of its Bluetooth backend. Idle read timeouts preserve the link
and partial framing while the correlated probe determines liveness. Detection
is bounded by the probe schedule and configured deadline, not instantaneous.

Source health reports `radio_node_id`, `radio_firmware`, `radio_verified_at`,
`failure_detected_at`, slow-operation counts, and last operation duration.
These describe the transport and verification age, not LoRa RSSI or SNR.
`probe_active`, its start and last completed duration, conservative-classification
reason counters, suppressed unchanged snapshots, and untrusted reported receive
time expose classification limits separately from dropped records. Routine
fast probes remain health indicators. `probe_coverage_limited` marks a probe
that lasts at least one second or actually demotes a packet; those windows and
unresolved receive-time evidence limit coverage. `unusable_snapshots` counts
catalog fields with no usable normalized metadata. Counters reset with the
source session and do not measure RF loss.
Bluetooth notification loss falls back to 500 ms queue polling; GATT operations
serialize and have deadlines. Empty Bluetooth reads mean no queued record,
while stream EOF closes the session. Whole protobuf values are written without
guessing MTU-sized fragments. Reconnection uses bounded backoff. Repeated
closures after verification can report `contended`; that state indicates a
possible competing client or unstable gateway, not proof of either cause.
The supervisor publishes that final diagnostic after confirmed collector exit
and retains the latest counters from that generation. Disconnected intervals
remain coverage gaps even after recent projection loss or a delayed backlog
drop. Coverage follows queued event time rather than the projector's later clock.

## Cache, provenance, and privacy

Node database snapshots, synthetic cached position/telemetry, records received
while a configuration probe is pending, and packets without sufficient live
reception evidence remain `device_cache`. The verified 2.8 cache rules require
explicit RSSI and receive time, confirmed LoRa transport, and a recent plausible
radio timestamp for live classification. Old buffered records do not become
live after a gateway recovers. Later firmware minor versions without a verified
cache profile remain conservative. Zero-valued measurements retain their
presence semantics; missing values are not invented.

Cached records can fill otherwise unknown metadata, but cannot inflate traffic,
freshness, or live signal evidence. Their class survives reconnect and delayed
spool replay. Direct receptions, reported Neighbor Info, and traceroute hops
remain separate directional evidence with their own provenance. Connection
filters preserve serial, Bluetooth, and TCP origins. The connected radio's
local state is not a new received RF packet.

The list that a radio sends when it connects also says whom it heard itself:
entries with zero hops, not over MQTT, with a signal and a time. Each session turns
those of the last 24 hours, at most 64, into one Neighbor Info report of the
connected radio, with the time of each reception. So the map has lines from the
start, before anything new arrives. Later probes repeat nothing, and a rule for new
neighbors does not count this list as news. An entry without a hop count, such as
one from older firmware, proves nothing and gives no line.

A fresh local report can update the connected radio's telemetry, position, and
reported Neighbor Info without counting as received RF traffic or an outer
signal measurement. Replay-shaped local records remain cache snapshots.
Unchanged normalized cache fields are suppressed only after durable admission;
buffer, queue, or spool loss leaves them eligible for a later probe. Snapshot
records do not consume the live ingress-rate budget, and reserved queue space
keeps a cache dump from occupying every live slot. Snapshot records that find no
free slot wait in a separate backlog of at most 2,048 records and follow as slots
become free, so a radio that knows a few hundred others delivers its whole list
with the first session. Records that still wait for the database take a slot too,
so a long list never turns a live packet into a delayed one. A new session or probe empties the backlog, because the
radio sends the list again. All buffers remain bounded,
and capacity loss is recorded explicitly.

Loss and attribution-uncertainty intervals have explicit internal kinds and
never advance the normal coverage timeline. Gap replay has a one-second batch
budget so a healthy backlog does not delay ownership-lease checks. Disconnect
cleanup is shielded from an overlapping stop request within its two-second cap.

The observation spool, events, and logs exclude message text. The
[message storage policy](MESSAGES.md) governs decoded text. An enabled
[virtual node](VIRTUAL_NODES.md) serves selected packets and a redacted
configuration snapshot, including its channel keys, to connected Meshtastic apps.
The [MQTT contract](MQTT.md) documents shared identity, deduplication, replay
fencing, and storage bounds.

Direct and MQTT collectors replace each decoded payload digest with a keyed
identity before queueing it. Both use the same connector-only key, so copies of
one payload remain comparable across transports. Without that key, a direct
source reports `observation_fingerprint_key_unavailable` and does not open its
radio connection. See [keyed payload identity](MQTT.md#keyed-payload-identity)
for configuration, rotation, backup, and restore requirements.

## Current resource evidence

One connector service admits five active collectors across direct and MQTT
sources, plus two concurrent saved MQTT checks. Additional enabled sources
remain visible as `capacity_wait`. Only one pending check is allowed per saved
MQTT row, so two overlapping checks require distinct rows. Direct sources have
no competing check process. The check of a new radio is a process of its own, at
most two at once, and these trials did not include it.

The connector limit is 1 GiB with swap disabled, one CPU, and 64 process slots.
The [owned mixed-source trials](../docs/implementation/2026-12-23-direct-source-resources.json)
preserve the earlier three-TCP-plus-MQTT and four-TCP-plus-MQTT runs. The latest
four-TCP-plus-MQTT run reached 647.83 MiB peak with seven simultaneous
collector/check children, zero swap, zero OOM events, and unchanged collector
PIDs and generations. All 18 receipts projected: 14 counted receptions/logical
packets and four excluded cache records. Every synthetic radio completed its
initial and periodic probes, stored its initial cache once, and suppressed the
unchanged periodic snapshot. All owned containers, networks, and volumes were
removed.

This is a bounded, small-catalog synthetic observation, not a sustained-rate,
maximum-catalog, physical Bluetooth, serial hardware, RF, or Tailscale capacity
claim. Deterministic transport tests use injected GATT clients and owned pseudo
terminals; runtime tests use loopback gateways, private spools, and PostgreSQL.
