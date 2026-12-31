# Unified observation and remote-node model

Status: confirmed user requirements, December 22, 2026, with protocol rules added December 23, 2026 as engineering defaults.

The primary workspace shows everything the configured sources can observe. It is not limited to radios BunnyUI owns or can administer. Meshtastic, MQTT feeds, MeshCore clients, and MeshCore repeaters participate in one map and statistics workspace, with topology available as another view.

## Core distinctions

| Concept | Meaning |
| --- | --- |
| Network | Configured logical namespace for interpreting identities and observations. Shared geography alone does not combine unrelated radio networks. |
| Source | A configured radio, reachable remote TCP endpoint, MQTT subscription, or supported MeshCore interface. |
| Node | A protocol/network-scoped radio identity, whether locally connected, remotely watched, or discovered from traffic. |
| Watched node | An explicitly enrolled remote identity or gateway whose visibility, health, and statistics should remain easy to access. |
| Observation | What a particular source reports at a particular time, including connection type, MQTT-bridge origin (`via_mqtt`), gateway, reception metrics, and available metadata. |
| Logical traffic | A deduplicated interpretation of one packet or message, linked to its separate receptions and reports. |
| Command path | A verified, authorized route for a specific operation. It may exist for only some sources or node operations. |

Protocol-native identifiers are not interchangeable. Meshtastic node IDs and MeshCore identities stay distinct. Matching names, positions, or owners are not identity proofs. Even within a protocol, conflicts must remain visible rather than silently merging incompatible identities. The [protocol rules](#protocol-rules-for-the-model) define networks, aliases, and packet identity.

## Remote enrollment

The owner has remote nodes that expose TCP and MQTT without local-network or physical-radio access. The product must accept these without requiring a local serial/BLE radio for that installation.

Proposed MQTT workflow:

1. Add an MQTT source with connection settings, topic filters, format, a logical network, and the channel keys needed to decode it.
2. Discover nodes from incoming traffic or add a known native node/gateway identity as a watched target.
3. Show observed metadata, traffic, position when available, gateway reports, reception evidence, and history in the unified workspace.
4. Attach another reachable endpoint, such as a remote TCP endpoint, when available. Preserve which source supplies each observation and which operations it supports.
5. Keep unknown, stale, or unavailable capabilities explicit. An enrolled node with no observations yet is a valid state.

Proposed TCP workflow: add an address reachable from the Linux server, establish its supported client protocol, discover local identity and capabilities, and associate it with existing observations only when identity/network evidence supports the association. A node having TCP enabled somewhere does not establish reachability from BunnyUI.

A Meshtastic radio serves one TCP client and closes the previous connection when another arrives. Setup and `Validate` state that connecting disconnects any other client of that radio, and ask for confirmation. When the remote side closes the connection repeatedly, the source enters a `Contended` state with a long backoff and dispatches no automated commands. Other apps connect through the BunnyUI [virtual node](virtual-node.md).

MQTT subscriptions provide observation access. The owner confirmed remote commands are required where supported. Transmitting a message, initiating diagnostics, and changing radio configuration are separate operations with different support requirements. Discover or explicitly configure a verified command path for each operation; do not promise arbitrary radio control through a broker subscription. If no supported command path exists, monitoring still works.

Commands to a node reachable only through MQTT come from a connected physical radio, never from the subscription. See [radio commands](radio-commands.md#commands-to-nodes-reachable-only-through-mqtt).

Meshtastic Protobuf uplinks and MeshCore observer feeds require format-specific adapters. Protobuf is the only Meshtastic format, because firmware 2.8 removed JSON. An adapter must describe whether signal values were measured locally, reported by a remote gateway, or unavailable. QoS redelivery, retained messages, reconnect replay, and duplicate gateways must not silently inflate logical traffic counts.

## Protocol rules for the model

These are engineering defaults, December 23, 2026, based on the [protocol evidence](../research/2026-12-23-protocol-behavior.md). They replace the earlier plan to define identity and deduplication during the data-model spike. The spike now tests them.

### Ingest classes

A radio sends its cached node database on every connection. Firmware 2.8 also sends cached positions and telemetry shaped as ordinary packets with synthetic IDs. Counting those as traffic would invent receptions, signal samples, and rule triggers after every reconnect.

| Class | Counts as traffic and link evidence | Can trigger a rule |
| --- | --- | --- |
| Live reception | Yes | Yes |
| Delayed record, replayed from the BunnyUI spool | Yes | No |
| Device cache snapshot | No. It may fill unknown node attributes, with the radio's reported time | No |
| Broker retained or backlog message | No. It adds history with its reported time | No |
| Import or replay | No | No |

The adapter records where the handshake ends and classifies the cached packets that follow. A contract test covers each supported firmware version. Connected Meshtastic radios need firmware 2.8 or later, and `Validate` names the version that it found. Radios heard over RF or MQTT can run any version. A record that cannot be classified as live is treated as cached.

### Networks and node identity

- Each source belongs to exactly one network, chosen at setup. The default is one network per protocol and region. Radio settings stay on each observation as context, so a local copy and an MQTT copy of one packet can still be matched.
- A node has an internal BunnyUI ID. Native identifiers are aliases with a time range: a Meshtastic node number with the public keys observed for it, or a MeshCore 32-byte public key.
- Key changes obey the observation's [authenticity class](access-model.md#who-is-trusted) so that an untrusted MQTT publisher or default-channel sender cannot freeze known nodes with a forged `NodeInfo` packet:
  - If a node has an operator-pinned key, a direct radio-handshake key, or a signature-verified key, an unsigned `channel encrypted` or `broker reported` claim with a different key is recorded as an `Unverified key claim` without replacing the trusted key or suspending operations. Repeated claims raise an Attention item.
  - A signed key change, a direct-connection key mismatch, or a conflicting key on a node whose earlier key was unverified raises a visible `Identity conflict`, retains the earlier key in history, and suspends direct messages, administration, and automation to that node until the operator reviews it.
- Full 32-byte public keys from verified MeshCore `ADVERT` frames or companion contact records establish canonical MeshCore node identity, with provenance for each claim. The current collector keeps short path references unresolved. Endpoint-prefix resolution would require a validated endpoint field and a single candidate within that network. A path reference alone gives no endpoint identity.
- Firmware 2.8 derives the node number from the public key, so a radio upgraded from an earlier version appears under a new number. The owner's radios already run 2.8, so this mostly concerns other people's nodes. BunnyUI may suggest a successor when the name, hardware, or position matches. Only the operator can link two identities.
- Linking is reversible and keeps the original immutable node ID on every stored observation and rollup row. A link group resolves member node IDs together at query time, so unlinking restores independent histories even after raw detail expires. Watched nodes, rules, and virtual-node bindings move only after review.

### Logical packet identity

| Protocol | Key within a network | Deduplication window |
| --- | --- | --- |
| Meshtastic | Sender and packet ID | 10 minutes from the first matching reception |
| MeshCore | The firmware's packet hash: payload type and payload, plus path length for trace packets | 2 minutes from the first matching reception |

- Anchoring the window to the first reception of that occurrence prevents repeated matches from sliding a window forward indefinitely.
- Payload bytes are not part of the Meshtastic key. Traceroute payloads change at every hop, and one gateway may upload ciphertext while another uploads the decoded packet.
- Records with packet ID 0 or no sender are never merged.
- Outside the 10-minute Meshtastic window and within 24 hours, a repeated `(sender, packet_id)` with identical payload or ciphertext is marked `possible replay`, linked to the earlier packet, excluded from logical packet counts, and blocked from triggering rules. If the decoded port, destination, or payload differs (for example, after an unpersisted packet-counter reset on a rebooted node), it creates a new logical packet with a `packet_id_reused` note.
- MeshCore frames carry no packet ID. Outside the 2-minute propagation window, a repeated content hash creates a new logical packet rather than locking out identical status or short text payloads for 24 hours.
- Within a single deduplication window, if the port, destination, or decoded payload differs under one key, store a suspected collision and show it. Traceroute, routing, and Neighbor Info payloads are exempt, because relays change them.
- A traceroute request and its reply are separate packets, linked by request ID.
- Hop limits, relay bytes, `via_mqtt` markers, paths, and signal values belong to the reception, not to the logical packet.

[Partitions, identity, and deduplication](runtime-and-operations.md#partitions-identity-and-deduplication) defines how storage enforces this, including out-of-order spool replay.

### Direct-link evidence

RSSI and SNR on a relayed packet describe the last relay, not the original sender. A reception supports a direct link from sender to receiver only when all of these hold:

1. It is a live or delayed reception.
2. For Meshtastic, `hop_start > 0`, `hop_limit == hop_start`, and `hop_start <= 7`. A `hop_start` of 0 can mean unknown on legacy firmware, so `hop_start == 0` with `hop_limit == 0` is not direct-link evidence on its own.
3. The reception did not arrive through an MQTT subscription or another IP path, and the packet does not carry `via_mqtt = true` (or another IP-bridge marker). A packet downlinked from MQTT onto local RF by a nearby gateway still carries its remote original `from` sender, so hearing that downlink locally is not a direct RF link to `from`.

The receiver is the local radio, or the gateway named in the MQTT envelope. The second case is its own evidence type, **gateway-reported reception**, because BunnyUI did not measure it.

A relayed reception contributes traffic and hop statistics only. A relay byte is one byte long and can match several nodes, so it may be shown as `Possibly via` and never creates an edge. For MeshCore, an empty flood path supports a direct edge, and path hashes identify candidates only.

### Encryption and decode state

MQTT payloads normally stay encrypted with the channel key. Without that key, an MQTT-only node has no name, position, telemetry, or neighbors.

- Channel keys are configured for each network and channel, and stored as [secrets](access-model.md#secrets). The source adapter decrypts on the server.
- Each observation records one decode state: decoded by the radio, decoded by the gateway, decrypted by BunnyUI, encrypted with no matching key, encrypted to another node, or decoding failed.
- A packet that cannot be decoded still counts as traffic, with its sender, destination, ID, hop fields, size, gateway, and signal values.
- Direct messages that use public-key encryption between other nodes cannot be read. The interface says so.
- A channel hash is one byte, so it can match several configured channels. A successful decryption decides the channel.
- Adding a key later does not rewrite history. The operator can run a bounded reprocess of retained ciphertext.
- Gateways choose what they upload. Coverage views state this, so missing MQTT data is not shown as radio silence.

### Traceroute values

- Divide each stored SNR by 4 to get decibels. The value -128 means unknown.
- Node `0xFFFFFFFF` is an unknown relay. It creates no node and no edge.
- Each SNR describes reception by the next node in the list, and the last value describes reception by the destination.
- If the list lengths do not match, leave the SNR values unassigned.
- Store the forward and return paths separately. A missing return path does not imply a symmetric route.
- Firmware writes 0 dB for a hop over MQTT, because that packet has no signal. A measured signal can also be 0 dB. The packet's MQTT flag decides for a request, and for the return path of a reply. The flag of a reply says nothing about the trip of its request, so 0 dB on the outbound path of a reply always counts as MQTT. This can hide a rare measured 0 dB.
- A hop that went over MQTT is stored as its own kind of link, `traceroute_mqtt`, without a signal. The map can show it. Counts, summaries, and analysis leave it out, because neither radio heard the other one. It is not a value of the evidence filter.

### Positions

Each position sample keeps optional coordinates, precision bits, fix time, receive time, and its origin. Origins include position packets, map reports, device caches, and operator overrides. The position fix time uses the GPS solution timestamp when the radio supplies it. The separate Meshtastic location-source field is reserved for future use in position history.

- Coordinates of 0,0 and missing coordinates mean that there is no position.
- A reduced-precision position is an area. A default-key channel allows 15 bits, a cell of roughly 700 m. Show the area, and show link distance as a range or not at all.
- Effective display position follows three deterministic rules while retaining every sample in position history:
  1. An operator override takes precedence and stays labeled `Overridden` until removed.
  2. When a newer coarser sample's precision cell still contains the previous finer fix (for example, a stationary node sending precise fixes on a private channel and 15-bit public map reports), keep the finer coordinate to prevent map jitter and show both ages.
  3. When a newer coarser sample's cell no longer contains the earlier finer fix, move the effective position to the newer coarse area so a moved node does not stay pinned to a stale coordinate.
- A node that stops sharing keeps its last position, marked with its age. Other traffic does not refresh that age.
- MQTT map reports are self-reported metadata, not RF receptions.

### Time

- The host's receive time orders events and drives windows, cooldowns, freshness, and partitions.
- Radio and sender times are stored as claims with a plausibility flag: absent, before 2020, more than 5 minutes in the future, or plausible.
- A backlog record takes its age from its original time only when that time is plausible. Otherwise its age is unknown.

### MeshCore sources

| Source | Observations | Needs | Transmits |
| --- | --- | --- | --- |
| Companion over serial, TCP, or Bluetooth | Available raw receive logs with RSSI and SNR, adverts, contacts, and explicitly fetched messages | The radio's only client session; firmware-specific capture limits | Only for commands |
| Companion request to a repeater or room server | Status, telemetry, and neighbor list | A login or guest password | Yes |
| Repeater serial CLI, stock build | Configuration, clock, local statistics, and a short neighbor list | Serial access | No |
| Repeater build with packet logging | Raw receive lines | Serial access, and a firmware change on that repeater | No |
| Third-party observer feed over MQTT | The format of the named tool and version | Broker access | No |

The owner chose to support both traffic observers: a companion radio and a repeater build with packet logging. When both hear a packet, it is one packet with two receptions. A stock repeater does not stream packets and provides status only.

Capture coverage and signal fields depend on the firmware and logging format. Companion receive logs can omit frames that exceed the serial frame limit. A repeater's raw hexadecimal line does not necessarily include RSSI or SNR. Preserve unavailable signal values as unknown; do not borrow a nearby statistics sample or claim complete traffic coverage. The MeshCore preparation record identifies the inspected versions and required fixtures.

Flashing a repeater is device maintenance. It needs the owner's go-ahead for that specific device, a confirmed identity, a saved configuration, and a way back to the earlier firmware.

Reading a companion's message queue removes those messages, so the operator confirms that no other app depends on the queue first. Channel sender names are unauthenticated and appear as claimed names.

## Unified presentation

- Start with all configured sources and protocol layers together. Preserve the selected time window and node when switching between map and topology.
- Offer filters for network, protocol, source, connection, watched nodes, age, and evidence type without forcing users into individual source pages.
- Keep nodes without map coordinates available in topology, lists, traffic, and statistics. Identify estimated or overridden coordinates explicitly.
- Keep local receptions, gateway-reported receptions, reported neighbors, traceroute paths, MQTT gateway relationships, and inferred links visually distinguishable.
- Consume Meshtastic Neighbor Info from local and remote sources as direct-neighbor evidence. Preserve the reporting node and per-neighbor SNR separately from the packet's reception metadata; see the Neighbor Info requirements.
- Show source health, observed-node freshness, command capability, and administration availability as separate states.
- Preserve local versus gateway-reported RSSI/SNR and the receiving endpoint. An MQTT link is not a radio hop, and a gateway report is not a local RF reception.
- Derive consistent per-node, per-source, per-link, and whole-observation-set statistics without claiming complete network coverage.
- Make topology, metrics, traffic queries, enrollment, watched targets, and capability data available through the same API used by the UI.

## Automation interaction

Rules can select networks, sources, watched nodes, or observed populations. Observation alone does not authorize or make an action available. Validate the target's command capability and the selected transmitting source before execution.

An event can be a new reception, a newly observed node, a logical message, or a derived state change. These have different deduplication semantics. A message heard by four radios and two MQTT gateways must not accidentally create six responses. The owner can explicitly choose several responders if desired; ordinary duplicate observations are not that choice.

Historical replay and retained MQTT data can update history while transmission-triggering actions remain subject to an explicit freshness policy. Rules must explain why an action was skipped, delayed, unsupported, or completed.

Distance-based hiding, discovery scopes, automatic cleanup, and raw-data retention are separate policies. A remote MQTT node must not disappear merely because it lies outside a local radio's maintenance radius.

## Acceptance scenarios

- Add an MQTT feed and watch a remote identity without LAN/serial/BLE access; its received traffic and history appear in the default workspace and API.
- Receive the same logical packet through multiple sources; show the distinct observations and one deduplicated logical-traffic interpretation.
- Add a reachable TCP path for a previously MQTT-observed node; preserve history and expose per-path capabilities without silently duplicating the node.
- Display a MeshCore companion and repeater with their different capabilities while retaining shared map/time filters.
- Keep a watched node with no position or no command path inspectable in the unified list, topology, and API.
- Simulate a rule against duplicate and retained observations; show the chosen responder, deduplication decision, skipped actions, and expected command lifecycle without transmitting.
- Reconnect twice to a radio with a full cache; reception counts, link samples, and rule runs do not change.
- Receive a relayed packet with strong signal; no direct link appears between its original sender and the receiver.
- Receive an encrypted packet without a key; it counts as traffic and explains why its content is unavailable. After the key is added, new packets decode.
- Receive one packet as ciphertext from one gateway and decoded from another, on both sides of midnight; it remains one logical packet.
- Upgrade a radio so that its node number changes; the old history stays intact, a successor is suggested, and nothing moves until the operator links them.
