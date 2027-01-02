# Names in Tailscale

Status: M5c behavior. This guide describes implemented behavior, not a deployed service. The [Tailscale integration](../docs/architecture/tailscale-integration.md) owns the publication contract, and the M5c brief records the engineering choices and the acceptance matrix.

A publication gives one [virtual node](VIRTUAL_NODES.md) a name of its own in a Tailscale network, such as `ht-ridge`. A Meshtastic app connects to the full name on port 4403 from every network that Tailscale reaches. One virtual node can use the [name of the web page](WEB_NAME.md#the-port-for-the-meshtastic-app) instead, without a token. The rest of this guide is about names with a device of their own.

## Processes

| Process | Owns |
| --- | --- |
| Publisher, `publisher/` | One Tailscale device for each name, with its private key. It is a Go program in its own container, without a database account, a stored key, or a radio |
| Publication keeper, `runtime/publication_keeper.py`, a thread of the connectors role | The stored Tailscale token, the four calls to the Tailscale API, and the plan that the publisher follows |
| Session service, `runtime/virtual_node_process.py` | Every app session, as for a local port |

The publisher and the connectors role share one private directory with two sockets, and both ends check that the other runs as the same user:

- `control.sock` belongs to the keeper. It sends the wanted names and the one-time keys. The publisher answers with what it observes. Every plan, name, and key carries a revision, so an old one changes nothing. A request to forget a name has only its ID.
- `apps.sock` belongs to the session service. The publisher passes each connection to it, after a PROXY protocol version 2 header with the address of the app and the ID of the publication. The session service requires that header here, and gives it no meaning on any other port.

A stopped publisher changes nothing for local ports, collection, rules, or messages. While the database is unavailable, the published names stay open with their last known settings. Without a publisher, or when it has said nothing for 20 seconds, every name says `Publisher not running`.

## API

| Request | Permission | Effect |
| --- | --- | --- |
| `GET /api/v1/publications` | `observe:read` | The states. Names, addresses, and device IDs are empty without `admin` |
| `POST /api/v1/publications` | `admin`, `radio:command`, `messages:read`, and `messages:send` | Adds a name to a virtual node that is on. With `replaces_id`, it is the second name of a name change. With `web_account` and no `label`, it uses the name of the web page for that account |
| `PUT /api/v1/publications/{id}` | `admin` and `radio:command`, and to turn on also `messages:read` and `messages:send` | Turns the name on or off, tries again, or accepts the present radio and account with `accept_binding` |
| `DELETE /api/v1/publications/{id}?revision=` | `admin` and `radio:command` | Starts the deletion. The list shows the name until its apps and its device are gone |
| `GET`, `PUT`, and `DELETE /api/v1/integrations/tailscale` | `admin` | Whether a token is stored, its state, and its expiry date. The token itself is never returned |

Every change has an idempotency key, a revision, and an audit record.

## States

`Published` needs a device that is connected to Tailscale, exactly the wanted name, and an open port. It does not promise that a phone can connect. Only an app that did connect proves that, and its time is a separate fact. A report older than 30 seconds becomes `Not confirmed`.

| State | Cause | What ends it |
| --- | --- | --- |
| `waiting_for_key` | No usable token, or Tailscale did not accept the one-time key. The code says which | A new token, or a person who tries again |
| `connecting` | The device connects, or waits for an approval in Tailscale | It ends by itself, or with the approval |
| `name_conflict` | Another device has the name, so Tailscale added a number | Another name, or a new name for the device in Tailscale. The port stays closed until then |
| `port_closed` | The virtual node is off, or the session service does not listen | The virtual node turns on |
| `binding_changed` | The virtual node now leads to another radio or remote node, or another account approved the name of the web page | An administrator reviews it |
| `expired`, `removed` | Tailscale ended the device | A person tries again. BunnyUI then deletes what is left of the old device and adds a new one, with a new address and the same name |
| `tag_refused` | The access rules do not define `tag:bunnyui` | A change of the rules, and then a person who tries again |
| `unavailable` | The publisher does not run, or does not answer | The publisher starts |

## The stored token

BunnyUI uses an API access token of Tailscale. Tailscale gives it every right of the person who made it, for at most 90 days, so BunnyUI limits its own use of it to four calls: read the expiry date of the token, create a one-time key, read a device, and delete a device.

- The app seals the token to the master public key and cannot read it back. Only the connectors role opens it.
- A one-time key is valid for one device and five minutes, and gives the tag `tag:bunnyui`. Only this key reaches the publisher.
- BunnyUI records that it made a one-time key before the publisher receives it, and accepts one new device for each key. It deletes only such a device, and only while that has no other tag than `tag:bunnyui`.
- An answer about a token that was replaced in the meantime says nothing about the new one.
- Names that work do not need the token. Without a valid one, BunnyUI cannot add a name, and a deleted name leaves its device in Tailscale.

The access rules must define the tag before the first name:

```json
"tagOwners": {"tag:bunnyui": ["autogroup:admin"]}
```

**A name has no password.** Every person and device that the access rules allow can read the radio's messages, receive the channel keys, and send as the radio. BunnyUI cannot read those rules.

## Changing and deleting a name

A name change adds a second name beside the old one. Both work, and the session limit of the virtual node counts both. `replacement_unproven` refuses the deletion of the old name until an app has connected through the new one, unless the request sets `accept_unproven`. Deleting the new name undoes the change.

A deleted name accepts no new app. Connected apps have up to 60 seconds, and then BunnyUI ends their sessions and deletes the device. A name that is deleted while its device joins waits for that device, for the same 60 seconds. If the device is still unknown then, the audit record says `device_left`, and an administrator has to look for it in Tailscale. Turning a name off closes it at once and keeps its device, so the same name and address return without a key, and the full name stays visible.

Only one name of a virtual node can be deleted at a time. `other_name_retiring` refuses the second, so two administrators cannot delete both.

While a virtual node changes to another radio, its name accepts no app. The change of one virtual node does not interrupt the names of the others.

## State of the publisher

The state directory holds the private key of each device. It is not part of a database backup, and the connectors role cannot read it. Two copies must never run, because both would claim the same devices.

To move it, update the destination to the same publisher version as the source. Stop the publisher, write the archive, and unpack it into an empty state directory:

```sh
(umask 077; set -C; publisher pack > names.tar)
publisher unpack < names.tar
```

With Compose, use the usual project, files, and environment on each host. Stop each publisher service first, then run these commands on the source and destination respectively.

```sh
(umask 077; set -C; docker compose run --rm --no-deps -T publisher pack > names.tar)
docker compose run --rm --no-deps -T publisher unpack < names.tar
```

`pack` refuses to run while a publisher is active or when it has no names. It marks the original first so only the destination can run after the move. A reported write failure clears that mark when the archive is incomplete. If the complete archive reached its writer before the error, the original stays marked to prevent both copies from running. `unpack` requires a complete archive and checks the file list in newly packed archives. Keep the archive private while transferring it, and delete it after verifying the move.

The [name of the web page](WEB_NAME.md#state) has its own directory in the same state.

After a database restore, a name whose device still exists in the state directory continues. A name without its device says `Removed in Tailscale`, and returns when a person tries again. A name that the restored database does not have stays closed. Its device stays in the list of Tailscale with the tag `tag:bunnyui`, and an administrator has to delete it there.

The publisher's Compose health probe checks the sidecar process heartbeat. Use the name's status in `Phone app` to verify that it can accept connections. `Published` requires a current report, a connected Tailscale device, the expected name, and an accepting port.

## Tests

`backend/tests/publications` holds the tests. `test_publisher.py` runs the real publisher program against a fictional tailnet, its API, and its phones, and `test_named_sessions.py` repeats the session tests of virtual nodes through a name. `publisher/internal/tailnet` is that fictional tailnet. It is based on the test control server in Tailscale's source, needs no account, and is part of no image. `go -C publisher test ./...` tests the publisher alone. `tests/foundation/publications.spec.ts` covers the interface.
