# Virtual nodes

Status: M5a behavior under owned synthetic fixtures, with one test over LoRa. This guide describes implemented behavior, not a deployed service. The [virtual-node contract](../docs/architecture/virtual-node.md) owns the wire, session, and access rules. The M5a brief records the engineering choices and the acceptance matrix.

A virtual node is a TCP endpoint for the Meshtastic apps. Several apps share one direct Meshtastic radio through it. An app never opens a connection to the radio, and its messages use the [shared command queue](COMMANDS.md).

## Processes

| Process | Owns |
| --- | --- |
| Source process | The radio, the snapshot, the redaction of secrets, the command queue, and the text of a message that waits |
| Session service, `runtime/virtual_node_process.py` | Every TCP port, every app session, and the recent messages |

The connectors role starts the session service only while a virtual node is on. Both processes talk through a Unix socket in the private runtime directory. Secrets are removed before anything enters that socket. An app stays connected while its source process restarts.

## Settings and API

| Request | Permission | Effect |
| --- | --- | --- |
| `GET /api/v1/virtual-nodes` | `observe:read` | Settings and status. The addresses of the port and of the connected apps are empty without `admin`. They leave the database when the virtual node turns off or its process ends |
| `POST /api/v1/virtual-nodes` | `admin` and `radio:command` | Creates a virtual node |
| `PUT /api/v1/virtual-nodes/{id}` | `admin` and `radio:command` | Changes it, with its revision |
| `DELETE /api/v1/virtual-nodes/{id}?revision=` | `admin` and `radio:command` | Deletes it. It must be off |
| `PUT /api/v1/virtual-nodes/{id}/administration` | `admin` and `radio:command` | Allows settings changes for 1 hour, or ends them |

Turning a virtual node on also needs `messages:read` and `messages:send`, because every app that reaches the port can do both. With `can_send` set to `false`, apps can only read: BunnyUI refuses their messages, and it refuses to allow settings changes. The permissions stay the same, so that nobody can turn sending on later without them. A save has to name `can_send`, so that an older client cannot turn sending on again without knowing it. Each change is audited.

A virtual node that is on always listens on `127.0.0.1`. An operator can add the local network and the tailnet, but only at the address that the host sets in `BUNNY_UI_VIRTUAL_NODE_LAN_ADDRESS` or `BUNNY_UI_VIRTUAL_NODE_TAILNET_ADDRESS`. The web interface cannot open another address. In a container, the address is `0.0.0.0`, and `BUNNY_UI_VIRTUAL_NODE_HOST_ADDRESS` and `BUNNY_UI_VIRTUAL_NODE_PORT` say where the host publishes it. The status then shows that host address, and a virtual node with another port reports `port_not_published`. The [deployment guide](../deploy/README.md#virtual-nodes) covers containers. A virtual node can also have a [name in Tailscale](PUBLICATIONS.md), which needs none of these addresses.

**The port has no password and no encryption.** Every device that reaches it can read the radio's messages, including direct messages and channel keys, and can send as the radio.

## Limits

| Limit | Value |
| --- | --- |
| Virtual nodes | 8 |
| Apps on one virtual node | 8, and at most 16 |
| Recent messages for an app that connects later | 250, for 24 hours, in memory only |
| Requests from one app | A burst of 200, then 5 each second |
| Unread data for one app | 1,000 messages. Telemetry and positions are dropped first, then the session ends |
| App messages that wait for the radio | 20 on one virtual node, for 60 seconds each |
| Requests that wait for an answer from BunnyUI | 20 on one virtual node |
| An app that vanished without closing its connection | Its place is free after 2 minutes |
| Unreadable frames in one session | 10 |
| Time for an app to start its handshake | 60 seconds |

The session service checks cached packet metadata against message deletions during each plan refresh and again before a new app receives recent messages. If that check fails or takes more than two seconds, that app does not receive the unchecked messages, and it continues with configuration and live traffic. A message that arrives during the check is live, and the app receives it. A node can use a packet number again, so the recorded message closest in time decides. If that message was deleted more than 10 minutes away from the cached packet, the packet stays in memory, but no app receives it until a closer message is recorded. Deleting text cannot recall packets an app already received.

A full cache of 250 messages holds at most 66 KB of packet data. A new app received it and the answer to its next heartbeat in 0.02 seconds over loopback. The Android app allows 12 seconds, and the iPhone app allows 5 seconds. The session service used about 120 MiB with 8 connected apps and a full cache. The connectors container has 1 GiB.

## What an app sees

- The radio's configuration, channels, and nodes, without the [redacted fields](../docs/architecture/virtual-node.md#secrets-in-the-configuration-replay). The snapshot comes from the last complete configuration of the radio and from later packets. A new app never causes a new configuration request to the radio.
- Each packet that the radio receives, and each message that another app sends, exactly once.
- A message that BunnyUI or another app sends, as a packet from the radio's own node and without the public key of its recipient. An app would take that key for the radio's own key and report a mismatch.
- A notice when the radio disconnects and when it returns, when a message is refused, and when BunnyUI cannot tell whether a message left the radio.

An app receives queue and routing results on the connection that sent the message. If that connection ends, a later connection can still see the usual message history. It starts with its own queue and routing results.

The Android app 2.8.5 shows two things that BunnyUI cannot change. It labels a message that another app sent as `Delivered to recipient`, because it received the packet. It keeps `Sending...` for a message without a result from the radio, and shows `Failed to deliver to mesh` after it starts again.

The iPhone app 2.7.30 has habits of its own:

- It marks a node as a favorite with the first direct message to it. BunnyUI refuses that change with a notice, and the message is not affected.
- It shows `No radio interface` for a message that was refused while the radio was away. In one test it sent such a message again by itself after the radio returned.
- After it is closed, a person has to choose the saved connection again.
- It offers no direct message to a node whose public key it does not have.
- Exchanging positions fails in the app, before anything reaches BunnyUI, when the phone has no location. BunnyUI requests the position of the other node and never transmits the location of the phone.

## Sending

The source process keeps the text in memory, and then submits a command that holds only metadata: time, target, size, and result. The [message history](MESSAGES.md) stores the text under the same rule as every other message of that channel or radio. The text appears in no log or export. If the source process stops before dispatch, the command is rejected and nothing is sent.

| Situation | Result for the app |
| --- | --- |
| Transmissions are paused | Refused, with a notice. A new installation starts paused |
| `can_send` is off for this virtual node | Refused, with a notice, also for a message that already waits. Receiving continues |
| The radio is away | Refused. Nothing is kept for later |
| The database is unavailable | Refused. Receiving continues |
| The packet ID was used before | Only the queue result. Nothing is sent twice |
| The process stopped after dispatch | `Outcome unknown`. Nothing is sent again |

## Settings changes

They are refused by default. After an administrator allows them, an app can change the owner, configuration, module, and channel sections of the connected radio for 1 hour. Saving the endpoint or its direct source ends that permission. The source process restores each hidden field, drops unrecognized fields, and refuses a write if a hidden value is missing or the complete frame exceeds 512 bytes. It checks the current radio binding, source generation, and revision when recording the audit entry. It then writes and reads the settings again.

Security settings, keys, restarts, resets, firmware, files, and settings of remote nodes stay refused. The notice then says that BunnyUI never does this for an app, and does not name an administrator. An endpoint for one remote node never changes settings, and its notice says so.

The iPhone app writes the phone's time zone by itself when the radio has none. That write is refused without a notice. It takes effect if it arrives while settings changes are allowed.

The network settings screen of the Android app asks for the radio's connection status. BunnyUI answers with an empty status, so the app shows no address of the radio.

## One remote node through a gateway

A virtual node can name one remote node. The app then sees the gateway radio as its own radio, because the gateway sends every packet, and sees only the remote node in addition. A notice names both the first time that an app connects from an address. Only direct messages and alerts between the gateway and the target appear, including during replay. The app can receive broadcast node information from the target. It still receives the gateway’s channel keys. An app that used the whole mesh of the same gateway before still lists the nodes that it saved then. Direct messages, traceroute, and requests for position, telemetry, and node information go to that remote node. Everything else is refused, including channel messages.

A remote node that does not answer produces `No response` in BunnyUI. It is not marked as offline, and no other route is tried.

## Failure of the database

A source with a virtual node keeps its radio and its apps while the database is unavailable. It writes nothing to the radio. When the database returns, the supervisor replaces the source process, and the apps stay connected. A source without a virtual node stops, as before.

## Try it without a radio

The rehearsal runs the real supervisor, session service, and projector against a fake radio and an owned test database:

```sh
BUNNY_UI_TEST_DATABASE_CONFIG="$fixture_state/connection.json" \
  uv run --locked python scripts/rehearse_virtual_node.py --directory /tmp/bunny-rehearsal
```

It listens on `127.0.0.1:14403` for the whole fictional mesh, and on `127.0.0.1:14404` for one remote node. Commands go to its control socket, for example `echo status | socat - UNIX:/tmp/bunny-rehearsal/control.sock`. The commands are `status`, `say <text>`, `lose`, `return`, `cut`, `open`, `quiet`, `answer`, `allow`, and `stop`.

## Tests

`backend/tests/virtual_node` holds the tests. `test_client_snapshot.py` replays the recorded handshake of the pinned firmware, and fails when a new protobuf field looks sensitive and has no decision. `test_radio_sessions.py` runs a real source process, session service, and PostgreSQL with a fake radio. `tests/foundation/virtual-nodes.spec.ts` covers the interface.
