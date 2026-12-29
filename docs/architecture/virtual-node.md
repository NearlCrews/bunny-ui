# Meshtastic virtual-node contract

Status: Meshtastic virtual-node compatibility is a confirmed requirement. The wire, session, and access rules below are engineering defaults, December 23, 2026. [Named Tailscale access](tailscale-integration.md) publishes this service and does not change its rules. MeshCore virtual nodes are not in scope. The [service guide](../../backend/VIRTUAL_NODES.md) describes what M5a implements.

A virtual node lets several Meshtastic apps use a stable BunnyUI endpoint. A radio's TCP API serves one client and closes the previous connection when another arrives. BunnyUI therefore owns the physical connections, and every phone or desktop client connects to BunnyUI. The owner confirmed that client setup must not depend on whether the application reaches the target through USB, Bluetooth, TCP, or an authorized LoRa gateway.

## Placement

The logical virtual-node binding is separate from the [physical source owner](runtime-and-operations.md#processes-and-the-path-between-them). The source process remains the only physical reader and writer. Client writes use the same admission and pacing as API and rule commands. A network provider, such as Tailscale, delivers TCP connections to the session service and has no protocol knowledge.

One session service owns every port and app session, outside the source processes. An app therefore stays connected while a source process restarts. Do not require a phone to change names, ports, or transport settings when an authorized upstream route changes. Keep logical target identity, current route, physical gateway identity, and supported operations separate in the application's binding contract. A transport change cannot silently change the logical target or bypass physical ownership.

## Wire behavior

- **Framing:** bytes `0x94 0xC3`, a 16-bit big-endian length, and at most 512 bytes of payload. Resynchronize on invalid bytes, and close the session after a bounded number of errors.
- **Handshake:** answer `want_config_id` with the configuration sequence, then echo the value in `config_complete_id`. Honor the configuration-only and nodes-only nonces (69420 and 69421). Send sections in the order used by the pinned firmware.
- **Snapshot:** the sequence comes from an in-memory snapshot maintained continuously by the source process from the initial handshake, inbound `FromRadio` updates, and authorized configuration changes. New virtual-node client handshakes never trigger a fresh `want_config_id` dump on the physical serial, Bluetooth, or TCP radio link. When the radio is disconnected, the session reports it and does not present cached state as live.
- **Heartbeat:** answer with `queueStatus`.
- **Packet IDs:** preserve non-zero IDs chosen by clients, and assign a coordinated non-zero packet ID when a client submits `id = 0`. Replayed packets keep their original IDs and receive times.
- **Delivery:** text sent in one session reaches the other sessions and the message history exactly once. The source process keeps a bounded `(packet_id -> origin_session)` correlation map so routing acknowledgments (`request_id`), queue errors, and administration responses return only to the session that caused them while updating the durable command record.
- **Recent messages:** the session service keeps up to 250 recent messages in memory for at most 24 hours, and sends them once to an app that connects later (owner decision, December 24, 2026). This memory never enters the database, logs, exports, or backups, and a restart clears it. The [message history](access-model.md#messages-and-locations) is separate and stores text only under its own rule. Deletion also applies to replay. If the session service cannot check deletion status, the app receives configuration and live traffic only.
- **Backpressure:** each session has a bounded send queue. When it fills, optional telemetry is dropped first. A client that remains behind is disconnected.

Supported apps and firmware versions are listed and pinned when testing starts. A new firmware release is unsupported until its handshake transcript passes.

## LoRa-only remote access

The requested workflow includes a stable named endpoint for the remote radio whose transport routing is handled inside BunnyUI. The gateway radio may supply the authorized LoRa path even though the remote radio has no IP interface and weak Bluetooth. The phone does not configure that path. BunnyUI distinguishes the logical target from the gateway that actually transmits.

Milestone 5a must prove a compatible session profile for this route before claiming support. Meshtastic exposes remote operations over LoRa, not a general tunnel of the complete local PhoneAPI. Test whether the pinned phone clients can use a target-oriented session with a supported subset, or need the gateway's truthful local identity and the remote radio selected as the remote target. Do not silently substitute the gateway as the requested target, fabricate the remote radio's full local configuration or packet stream, or make outbound packets appear to originate from the remote radio when the gateway radio sent them. Unsupported operations fail explicitly; they never fall back to unapproved Bluetooth, MQTT, or configuration changes. If a faithful remote endpoint cannot pass, report that compatibility gap and compare another physical access path rather than presenting an imitation as equivalent.

Acceptance in milestone 5a includes a phone connected only to the named BunnyUI endpoint, the correct logical target, one supported request, an explicit unsupported operation, truthful sender/request/reply evidence, and recovery without phone-side transport changes. Record the demonstrated session profile and limitations for each pinned client. The LoRa acceptance did not exercise remote administration. This does not enable administration on an unauthenticated TCP listener by default; the existing permission, exposure, and temporary administration rules still apply.

### Demonstrated session profile

The Android app 2.8.5 accepts a target-oriented session with the gateway's truthful identity. The app shows the gateway as its own radio, BunnyUI sends it the target as the only other node, and a notice at the first connection names both. This was demonstrated with a fake gateway and a fake target, not over LoRa.

| Request in the app | Result |
| --- | --- |
| Direct message to the target, and its reply | Works. The gateway is recorded as the sender |
| Traceroute of the target | Works. The app shows the route |
| Position, telemetry, and node information of the target | Each request left the gateway for the target only. How the app shows the answers was not recorded |
| Message in a channel | Refused, with a notice |
| Settings of the gateway or of the target | Refused, with a notice |
| Message while the target does not answer | The app keeps `Sending...`, and shows `Failed to deliver to mesh` after it starts again. BunnyUI records `No response` |
| Message while the gateway is away | Refused, with a notice. It does not leave later |
| Return of the gateway after an outage | The app stays connected and sends again without a change on the phone |

The iPhone app 2.7.30 and the desktop app 2.8.5 accept the same kind of session, with the same fake nodes:

| App | Demonstrated | Not tried |
| --- | --- | --- |
| iPhone 2.7.30 | The notice names both nodes. A direct message to the target got its reply. A channel message and a new name were refused | Traceroute, requests for position or telemetry, a silent target, and an outage of the gateway on this kind of endpoint |
| Desktop 2.8.5 | The notice names both nodes. A direct message to the target got its reply. A channel message was refused | The same as the iPhone, and settings changes |

After closing the iPhone app, choose the saved connection again.

The iPhone app also reached a physical target over LoRa through a physical gateway, using only the BunnyUI address. This check covered direct messages, node information, a refused channel message, and a gateway outage. A test client covered the traceroute and the position. The Android and desktop apps have not used a real radio.

## Intermittent gateway transport

An upstream Bluetooth-to-TCP gateway can keep TCP open after losing Bluetooth. TCP reachability, unrelated traffic, and uncorrelated heartbeat replies do not establish radio recovery. The source verifies the expected radio through a fresh correlated local configuration request, with bounded operations and backoff. A late old response cannot complete a new probe. Cached upstream snapshots keep their original freshness and never become new mesh traffic.

During upstream failure, downstream client sessions remain open where the pinned client protocol permits it, with explicit unavailable state and bounded cache replay. Client writes fail or remain explicitly queued under their command deadlines; they never receive fabricated transmission or completion evidence. No automatically retried write crosses an uncertain old session. Reconnection restores the verified upstream before normal forwarding resumes, without a repeated client handshake forcing another physical configuration dump.

## Access policy

A virtual-node port has no client authentication. Reaching the port is the only admission control, so every client is treated as an untrusted host on the LAN or tailnet.

- A listener is off until the operator enables it. LAN and tailnet exposure are separate settings, each with a stated bind address. LAN exposure is off by default.
- Limit concurrent sessions, frame size, and send rate for each session.
- The publish review states who can reach the port. BunnyUI cannot read or enforce tailnet grants from the listener.

| Client request | Default |
| --- | --- |
| Configuration and node replay, received packets | Allow, with the redactions below |
| Text, position request, telemetry request, traceroute | Allow within source pacing |
| Reading configuration through an administration request | Emulate from the redacted snapshot |
| Setting the time | Accept and ignore. Nothing in BunnyUI sets the clock of a connected radio yet. Milestone 7a decides that rule, because live reception needs a correct radio clock |
| Configuration, module, channel, owner, or node-info writes | Reject |
| Key import or export, reboot, reset, firmware update, and file transfer | Reject |
| Waypoints, and announcements of the phone's own position, name, or measurements | Reject |
| Administration of a remote node | Reject |
| MQTT client proxy messages | Reject |
| Any other port number that changes device state | Reject |

A rejected request returns the protocol's error where one exists, and is recorded. A request type that BunnyUI does not recognize is rejected and counted, not forwarded.

### Secrets in the configuration replay

A real radio sends its complete security and network configuration to any connected client. A faithful copy would disclose the private key. The replay therefore never includes:

- `security.private_key` or `security.admin_key`
- the administration session key
- `network.wifi_psk`
- `module_config.mqtt.password`
- `config.bluetooth.fixed_pin`
- `deviceuiConfig.pin_code` and `config.device_ui.pin_code`

In addition, `module_config.mqtt.proxy_to_client_enabled` is always emitted as `false` in the client replay even when BunnyUI runs the client proxy for that radio. Otherwise mobile apps see `proxy_to_client_enabled = true` and automatically open competing broker connections using the redacted password while sending rejected `mqttClientProxyMessage` frames.

Channel keys are included, because apps need them to show and share channels. The publish review says so. The radio performs encryption, so apps do not need the private key to read or send direct messages through it. Confirm in milestone 0 that each pinned app tolerates an empty redacted `security.private_key` without showing a false key-corruption warning.

### Optional administration

`Allow administration` is a setting on each listener. It requires the `admin` permission, shows which networks can reach the port, and stays visible while it is on. It turns off after 1 hour by default.

Security settings, remote nodes, and every action outside the owner, configuration, module, and channel sections stay refused while it is on (owner decision, December 24, 2026).

A write to a section that was redacted or overridden in the replay (including `proxy_to_client_enabled` and redacted passwords or keys) is merged with the stored radio values, or it is rejected. A blank redacted field is never written to the radio. Without this rule, an app that saves its network or MQTT settings would erase the Wi-Fi password or disable BunnyUI's client proxy.

## Acceptance

1. A transcript of a real handshake, recorded from the firmware simulator or a BunnyUI radio for each pinned firmware version, replays identically apart from the documented redactions.
2. Each pinned app completes its handshake, shows nodes and channels, sends a message, and receives a reply through a fake radio.
3. Two apps connected at once see each other's messages exactly once.
4. No client can obtain a redacted field, and configuration writes are refused under the default policy.
5. With administration enabled, saving a redacted section leaves the stored secret unchanged.
6. When the radio disconnects, apps stay connected, see that state, and recover without a duplicate message.
7. When the database is unavailable, passive forwarding continues and new messages from apps are refused.
