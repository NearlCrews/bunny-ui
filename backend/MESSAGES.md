# Messages

Status: M5b behavior under owned synthetic fixtures. No real radio took part in its tests. This guide describes implemented behavior, not a deployed service. The [access model](../docs/architecture/access-model.md#messages-and-locations) owns the privacy rules, and the M5b brief records the engineering choices and the acceptance matrix.

BunnyUI keeps the channel and direct messages of each Meshtastic network, sends messages through one of its direct radios, and shows what is known about their delivery. MeshCore messages are not part of it.

## What is stored

| Kind | Text | Default |
| --- | --- | --- |
| Channel | Stored, with a switch for each channel | On |
| Direct, to or from one of the direct radios | Stored, with a switch for each network | On |
| Direct, between other nodes | Never, and no message appears | None |

The rule is the same for a message that a source received, that a person or a connected app sent, and that a rule sent. A message whose text is not stored still appears, with its sender, time, and receptions. Its text shows as `not_stored`.

A channel is identified by its name within a network. Two radios of one network that know a channel under the same name share its conversation and its setting.

| Data | Kept for |
| --- | --- |
| Text | 1 to 90 days, set for the installation. Default: 30 days |
| Sender, time, delivery, receptions, and decoding record | 90 days |
| Text that waits for the projector | Deleted by the transaction that classifies the message, and after 24 hours at the latest |
| Text of a queued message whose conversation stores none | Deleted when its command is dispatched or ends |

On upgrade, channels whose saving switch was never set start saving new text. Explicit choices stay in effect. The upgrade does not fill in older text.

Text that is still on its way is not in backups. Stored text is. A deletion does not reach a backup that already exists.

Text never enters an event, a log, an export, an audit record, or the spool of a source. Search words follow the same rule: search uses a `POST` request body so words never enter a URL, access log, event, audit record, or error. The event `messages.changed` names nothing, because every observer can receive it. `GET /api/v1/snapshot` exposes `messages_cursor` (`"{epoch}:{messages_sequence}"`), which advances only when `messages.changed` is emitted so open screens do not reload on unrelated mesh events. While the database is away, a source process holds the text of up to 500 messages in memory, for up to 24 hours. If that process also stops, those messages arrive without their text.

## Requests

| Request | Permission | Effect |
| --- | --- | --- |
| `GET /api/v1/conversations` | `messages:read` | The networks with their settings, the direct radios, `unread_total` (capped at 1,000), `max_sequence`, and up to 500 conversations ordered newest-first with empty conversations last and keyset pagination via `before` and `limit`. Each conversation carries its unread count, `latest_sequence`, `peer_wrote_last`, `replies_to_you`, and newest non-reaction message. A reaction is not shown there and never counts as unread |
| `POST /api/v1/conversations` | `messages:send` and `messages:read` | Opens the direct conversation of one radio and one node. It sends nothing |
| `GET /api/v1/conversations/{id}/messages` | `messages:read` | One page from newest to oldest, with opaque `(at, id)` cursors (`before` and `after`), jump anchors (`around` and `anchor=latest\|unread`), `first_unread_id`, `reply_preview`, and `reactions=listed\|attached` (default `listed` for older clients; `attached` counts only non-reaction messages toward `limit` and attaches reactions to their parent message). `to_you` marks a received message that answers an own message or mentions an own radio, by the rule of `replies_to_you`. A sender has its newest `short_name`, when it reported one |
| `POST /api/v1/messages/search` | `messages:read` | Searches local stored non-reaction text within the configured retention window with literal `%`, `_`, and `\` matching, optional conversation, sender, and date filters, keyset pagination, and unsearchable channel and missing-text counts. Returns `404 conversation_not_found` for an unknown conversation |
| `POST /api/v1/conversations/{id}/messages` | `messages:send` and `messages:read` | Queues a message, a reply, or a tapback. Normalizes `\r\n` and `\r` line endings to `\n` before checking |
| `POST /api/v1/commands/{command_id}/cancel` | `messages:send` and `messages:read` for the original sender, or `radio:command` | Cancels a waiting message |
| `GET /api/v1/conversations/{id}/senders` | `messages:send` and `messages:read` | The radios of the conversation, and why one of them cannot send |
| `PUT /api/v1/conversations/{id}/read` | `messages:read` | Moves the read position forward with `sequence`, and the review position with the optional `reviewed_sequence`. Returns the read position and `replies_to_you` |
| `PUT /api/v1/conversations/read` | `messages:read` | Moves both positions forward across conversations with unread messages or replies to review (optionally filtered by `network_id` and bounded by `up_to_sequence`) |
| `PUT /api/v1/conversations/{id}/storage` | `admin` and `messages:read` | Turns the text of a channel on or off |
| `GET /api/v1/message-retention` | `messages:read` | The installation-wide number of days, revision, and edit capability |
| `PUT /api/v1/message-retention` | `admin` and `messages:read` | Changes the retention with `days`, `revision`, and an `Idempotency-Key` header |
| `PUT /api/v1/message-policies/{network_id}` | `admin` and `messages:read` | Turns the text of direct messages on or off |
| `DELETE /api/v1/messages/{id}/text`, `/conversations/{id}/text`, and `/message-text` | `admin` and `messages:read` | Deletes the text of one message, one conversation, or everything |
| `GET` and `POST /api/v1/decoding-jobs` | `admin` and `messages:read` | Lists jobs, or starts one |
| `POST /api/v1/decoding-jobs/{id}/stop` and `/continue` | `admin` and `messages:read` | Stops or continues a job |

Changes of storage, deletions, and jobs are audited without any text. Turning storage off keeps the text that is already stored. Read requests take no locks, so a page already being read during a deletion can still show that text for that moment; `messages.changed` tells open views to reload, and every read started after confirmation sees the deletion.

Shortening retention immediately hides expired text from conversations, messages, reply previews, and search. The oldest covered message also limits a conversation summary, its request payloads, and its model replies. Maintenance removes expired copies in batches. Lengthening retention applies to text that has not already expired. The audit records the old and new durations.

The downgrade from migration 34 preserves stored text and refuses if the earlier code cannot honor the retention duration or the recorded expiration cutoff. The downgrade from migration 18 refuses while stored text or a message from the browser exists, because the earlier code can read neither. Restore a backup instead.

Every browser session of the owner shares one read position for each conversation. An API credential has its own. Only non-reaction text that arrived live, or that a source delivered late from its spool, counts as unread. Reactions, retained, cached, imported, and decoded messages do not.

`replies_to_you` counts received messages that answer an own message, or that contain the ID or the whole name of an own radio. It holds a `count` of up to 100, and the `next_id` and `next_sequence` of the oldest one. The search reads the newest 2,000 received messages after the review position, so a busy channel that nobody opens stays cheap. A second position for each account and conversation, `reviewed_sequence`, says how far these messages were reviewed. It follows the order of storage, moves only forward, and is independent of the read position, so a reply still waits after its conversation was read. A reply counts without stored text, and a mention needs it. Messages that do not count as unread, and messages with deleted or expired text, never count here. When a read finds nothing that waits, the review position follows the read position. The migration starts every known account at the newest message. An account that comes later starts with everything that is saved, as it does for unread messages.

Message cursors encode `(at, id)` without a sequence, so they keep working after a boundary row expires. If a delayed earlier reception moves a message timestamp earlier, that message can appear on two adjacent pages; clients merge messages by ID.

## One message

Several sources can hear one packet. The projector joins their receptions by network, conversation, sender, and packet ID, so the message appears once with up to 16 named receptions. A copy joins its message at any age. It decides whether text may be stored under the same locks that a deletion takes. Text that was written before a deletion is not stored, however late its copy is. If a later copy proves that a stored text is that old, BunnyUI removes the text. For a retained packet, the time that its gateway reported decides. An earlier gateway report for the same stored message also brings its expiration forward. If that time is missing or not plausible, the message appears without its text. A message older than 90 days is not recorded.

If a second packet within 10 minutes has the same sender and number but different text, the first text stays, and the message is marked as conflicting. After that time, it is another message, because a node can use a number again. `verified` appears only for a message with public-key encryption. A name in a channel proves nothing.

## Sending

A message uses the [shared command queue](COMMANDS.md), with its pauses, pacing, and evidence. It has at most 200 bytes, and leaves within 10 minutes or not at all. A direct message needs the public key of its target, because without it other nodes could read the text. The queue checks for an identity conflict or a different recipient key both at submission and before dispatch. A channel message needs a radio that has a channel with that name.

The text is stored in the transaction that creates the command. A restart of any process neither loses nor repeats the message. The same `Idempotency-Key` always names the same message. A different conversation, sender, kind, or answered packet returns `idempotency_conflict`. A reply must name a sent or received message in that conversation. A different body also conflicts while its text is stored. Without stored text, BunnyUI cannot compare bodies and returns the original message. It keeps no separate digest for retry comparison. Tapbacks fit on one line and use up to 16 UTF-8 bytes.

| State | Meaning |
| --- | --- |
| `waiting` | The message is in the queue. It can still be canceled by an authorized caller (`delivery.can_cancel`) |
| `dispatched` | BunnyUI handed the message to the radio or its broker proxy, and has no proof yet that the radio transmitted it over RF. Channel messages without transmission proof stay `dispatched` |
| `sent` | The radio reported transmission (`transmit_report`), another gateway reported receiving it over RF (`broker_copy` without MQTT), or a non-conflicting message has a live or delayed non-MQTT RF reception from another source or from the sending radio with at least one hop |
| `delivered` | The target confirmed it. A channel message never has this state |
| `no_confirmation` | The target did not answer within 2 minutes. The message may still have arrived |
| `refused` | It did not leave. The reason names the cause |
| `unknown` | The connection ended while the message was leaving. BunnyUI does not send it again |
| `expired`, `canceled` | It did not leave |

`delivery.earliest_send_at` is populated only while `delivery.state` is `waiting`. `delivery.evidence` exposes chronological sanitized command evidence (including `source_name`, `gateway_name`, and inconclusive errors such as `max_retransmit` and `timeout`). Deleting the text of a waiting message does not stop it. Cancel it instead.

## Decoding stored packets later

BunnyUI keeps the encrypted content of packets that it cannot read. After a channel key was added, an administrator can start a job for that key and a range of up to 90 days. The job runs in the connectors process, which alone can open a channel key. It contacts no radio, sends nothing, and starts no rule.

A packet counts as decoded only if its channel hash or channel name matches, its content is a well-formed message of a known type, and its text is valid. Meshtastic channel encryption has no integrity check, so these checks are what separates a match from noise.

The stored packet does not change. A separate record names the job, the channel, the revision of its key, and the time. A text message also joins its conversation, under the storage rule of that conversation, and never counts as unread. Other types of packets get only the record. Packets stored before migration 18 have no channel hash. For them, the channel name must match.

A job works in batches of 1,000 packets and continues after a restart. One job for each channel can run at a time. A second pass over the same range adds nothing. A job ends with `channel_key_changed` if the key is replaced while it runs.
