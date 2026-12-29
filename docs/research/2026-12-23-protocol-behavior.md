# Protocol behavior evidence

Checked December 23, 2026, by reading upstream source and documentation. No radio, broker, or running service was contacted. The owner reports that every Meshtastic radio runs 2.8 or later. The exact versions, and the MeshCore repeater's firmware, have not been read from the devices.

Firmware tags reviewed: Meshtastic `v2.7.26.54e0d8d` (latest stable, June 24, 2026) and `v2.8.3.65961e2` (November 30, 2026). Every 2.8 release is marked as a prerelease.

## Meshtastic 2.8 changes that affect the design

| Change | Evidence | Effect |
| --- | --- | --- |
| The node number is derived from the public key, so an upgraded radio gets a new number | [2.8 announcement](https://meshtastic.org/blog/lets-talk-about-2-8/), and `NodeDB.cpp` at the 2.8.3 tag | Identity must survive a number change |
| MQTT JSON is gone. `MQTT.cpp` refers to `jsonTopic` nine times at 2.7.26 and never at 2.8.3 | [2.7.26 source](https://github.com/meshtastic/firmware/blob/v2.7.26.54e0d8d/src/mqtt/MQTT.cpp), [2.8.3 source](https://github.com/meshtastic/firmware/blob/v2.8.3.65961e2/src/mqtt/MQTT.cpp) | Protobuf is the primary format |
| After the handshake, the radio sends cached positions and telemetry shaped as ordinary packets with synthetic IDs | [`PhoneAPI.cpp` at 2.8.3](https://github.com/meshtastic/firmware/blob/v2.8.3.65961e2/src/mesh/PhoneAPI.cpp). Absent at 2.7.26 | Cached data must be classified before counting |
| Position and telemetry broadcasts are off by default, and precise positions are not sent on public channels | 2.8 announcement | Expect fewer and coarser positions |
| Nodes sign broadcasts, and the default policy still accepts unsigned packets | 2.8 announcement | Store the signature state as provenance |

## Meshtastic behavior in both versions

| Behavior | Evidence |
| --- | --- |
| A new TCP API connection closes the previous one | `ServerAPI.cpp`: "Force close previous TCP connection" |
| The client configuration sequence includes the full `config.security` and `config.network` sections | [`PhoneAPI.cpp`](https://github.com/meshtastic/firmware/blob/master/src/mesh/PhoneAPI.cpp) |
| Local administration packets are accepted unless the node is managed | [`AdminModule.cpp`](https://github.com/meshtastic/firmware/blob/master/src/modules/AdminModule.cpp) |
| Client limits: traceroute every 30 seconds, position and similar types every 10 seconds, and text every 2 seconds | `PhoneAPI.cpp` |
| Neighbor Info: 6-hour default, 4-hour minimum, and one reply per 3 minutes. Over-the-air entries carry no receive time, and an entry is kept for twice the neighbor's interval | [`NeighborInfoModule.cpp`](https://github.com/meshtastic/firmware/blob/master/src/modules/NeighborInfoModule.cpp), [`Default.h`](https://github.com/meshtastic/firmware/blob/master/src/mesh/Default.h) |
| Traceroute SNR is stored as decibels multiplied by 4, and -128 means unknown | `TraceRouteModule.cpp` |
| A `hop_start` of 0 can mean unknown, not direct | [`mesh.proto`](https://github.com/meshtastic/protobufs/blob/master/meshtastic/mesh.proto) |
| MQTT payloads normally stay encrypted with the channel key | [MQTT documentation](https://meshtastic.org/docs/software/integrations/mqtt/) |
| Positions on a channel that uses the default key are limited to 15 bits of precision | [Channel documentation](https://meshtastic.org/docs/configuration/radio/channels/) |

## Commands through a physical radio and MQTT

Read in [`MQTT.cpp`](https://github.com/meshtastic/firmware/blob/v2.8.3.65961e2/src/mqtt/MQTT.cpp) and [`Router.cpp`](https://github.com/meshtastic/firmware/blob/v2.8.3.65961e2/src/mesh/Router.cpp) at 2.8.3:

- `Router::send` publishes the radio's own packets to MQTT and also transmits them over RF.
- `MQTT::onSend` publishes the decoded packet when MQTT encryption is off, including the radio's own direct messages. It never publishes a packet that arrived through MQTT.
- A downlink is accepted only on a channel with downlink enabled. An encrypted direct message for another node is accepted only when the gateway knows both the sender and the target.
- Decoded administration packets from MQTT are dropped. A node with `ignore_mqtt` set drops every packet that came through MQTT.
- When the radio's own packet returns from the broker, the radio generates an implicit acknowledgment to itself.
- On a broker without a private address, another node's packet that the gateway can decode is uplinked only when that node set its OK to MQTT flag.
- With the client proxy on, MQTT messages pass through the connected client in both directions. The Python library exposes both directions.

The Linux build accepts `--sim`, described as "Run in Simulated radio mode" in [`PortduinoGlue.cpp`](https://github.com/meshtastic/firmware/blob/v2.8.3.65961e2/src/platform/portduino/PortduinoGlue.cpp). It has not been run for this project yet.

## Meshtastic Python library 2.7.11

Read at the `2.7.11` tag of [meshtastic/python](https://github.com/meshtastic/python/tree/2.7.11/meshtastic):

- `__init__.py` creates one module-level publishing thread that every interface shares.
- `mesh_interface.py` sleeps in a loop while the radio's transmit queue is full.
- `tcp_interface.py` waits 1 second and makes one reconnect attempt.
- No public interface for raw `FromRadio` or `ToRadio` frames was found.
- 2.7.11 is the newest release on PyPI. Its definitions lack `xeddsa_signature`, which the unreleased `master` branch has.
- The [2.8.3 definitions](https://github.com/meshtastic/protobufs/blob/v2.8.3/meshtastic/mesh.proto) make `rx_time` and `rx_rssi` optional, so a missing value differs from zero. In 2.7.11 they are plain fields, so a missing RSSI reads as 0 dBm.

## MeshCore

Read on the `main` branch of [meshcore-dev/MeshCore](https://github.com/meshcore-dev/MeshCore). Pin a commit before implementation.

- A stock repeater does not stream packets. Raw receive lines need a build with `MESH_PACKET_LOGGING`.
- A companion radio pushes every raw received frame with its signal values (push code `0x88`).
- Reading a companion's message queue removes those messages, so another app will not receive them.
- Packets have no ID. The firmware's own hash covers the payload type and payload, plus the path length for trace packets.
- Path entries are short hashes of a public key, so different nodes can share one.
- Channel messages carry an unauthenticated sender name. See the [payload documentation](https://github.com/meshcore-dev/MeshCore/blob/main/docs/payloads.md).
- MQTT observer feeds come from third-party tools, not from the firmware.

## Existing virtual nodes

The [MeshMonitor documentation](https://meshmonitor.org/configuration/virtual-node.html) states that its virtual node has no login, sets no fixed client limit, recommends 3 to 5 clients, and blocks `ADMIN_APP` and `NODEINFO_APP` from clients. It forwards text, positions, telemetry, traceroutes, and other data packets. Whether Neighbor Info is forwarded completely has not been tested.
