# Manual diagnostics and identity review

Status: implemented and accepted in M4a with owned fixtures. This guide describes the implemented service contracts, not a deployed radio service. The [command architecture](../docs/architecture/radio-commands.md) owns the requirements, and the M4a result owns the acceptance status.

## Observation, trust, and control

All collected nodes remain visible without management access. `observe:read` permits command readiness and recorded history. `radio:command` permits manual diagnostics and cancellation before dispatch. A credential with both `messages:send` and `messages:read` can also cancel its own waiting messages. Changing the application transmission pause requires both `radio:command` and `admin`. Identity pinning and explicit linking require `admin`.

Key review retains public evidence and provenance. Unsigned claims cannot replace a trusted key or freeze authorized diagnostics. A genuine trusted conflict requires an explicit revisioned decision for operations that depend on that identity. These controls never return private keys or change a physical radio's identity. Signature-verified MeshCore senders use the same trust store; repeated matching evidence preserves an operator pin. Metadata updates lock and refresh identity state so they cannot restore obsolete trust warnings.

Explicit same-network/protocol groups combine supported node-filtered history at query time. Workspace and page responses include `linked_identity`; summaries include `linked_identities`. Stored node IDs, watched states, source bindings, observations, and summary dimensions remain independent. Unlinking restores independent selection without rewriting facts. Command history remains scoped to the actual requested target, so historical sends do not move to another physical identity.

## Supported contracts

| API | Behavior |
| --- | --- |
| `GET /api/v1/nodes/{node_id}/identity` | Current public-key trust and conflict evidence |
| `PUT /api/v1/nodes/{node_id}/identity` | Revisioned, idempotent operator pin decision |
| `GET /api/v1/nodes/{node_id}/identity/history` | Bounded decision history |
| `GET /api/v1/nodes/{node_id}/identity/link-candidates` | Bounded name/native-ID search within the same network/protocol |
| `GET /api/v1/nodes/{node_id}/identity/links` | Current group with `active=true`, or reversible history with `active=false` |
| `POST /api/v1/identity-links` | Explicitly link two to 32 distinct identities |
| `POST /api/v1/identity-links/{group_id}/unlink` | Revisioned unlink retaining historical membership |
| `GET /api/v1/nodes/{node_id}/commands/capabilities` | Current verified physical-source choices and missing prerequisites |
| `GET`, `PUT /api/v1/commands/control` | Read or revision/epoch-bound change to the global transmission pause. The pause covers what people, rules, and phone apps send. The MQTT traffic of a [radio that uses the client proxy](../docs/architecture/radio-commands.md#radios-without-their-own-network-connection) continues. |
| `POST /api/v1/commands` | Queue a manual diagnostic with an explicit target and physical source |
| `GET /api/v1/commands` | Bounded newest-first history; optional `node_id`, `source_id`, and continuation |
| `GET /api/v1/commands/{command_id}` | Original request, lifecycle, and retained evidence |
| `POST /api/v1/commands/{command_id}/cancel` | Cancel only before dispatch |

Mutations require the ordinary authentication, origin, and `Idempotency-Key` contracts. Preserve the exact key and body when a response is lost. An exact accepted submission can recover its result even if its source subsequently disconnects. Changing intent under the same key conflicts. Pause changes also name the installation epoch, so a restored backup cannot silently resume an old browser's request.

The initial Meshtastic catalog contains traceroute, node information, position, device telemetry, and neighbor information requests. All callers share the durable queue and pacing of the actual sending radio. The dispatcher uses the collector's existing connection. MQTT observation subscriptions never gain publication authority. MeshCore command paths, remote administration, messaging, compatible virtual-node client sessions, and endpoint publication are explicitly unavailable until their respective support and acceptance exist.

## Delivery evidence and intermittent links

Dispatch and pacing commit before a physical write. A write failure, lost process ownership, or abandoned session produces `Outcome unknown`; reconnect does not blindly resend it. Queued requests can expire or be canceled. A dispatched request cannot be recalled. Missing diagnostic data produces `No response`, which does not establish a failed link.

The API distinguishes accepted, queued, dispatched, broker accepted, gateway handled, transmitted, completed, no response, rejected, outcome unknown, expired, and canceled. Broker acknowledgment, a self-echo, and a local self-acknowledgment do not complete diagnostics. A decoded matching target reply can complete a request while retaining its authenticity class and MQTT provenance. Correlation does not authenticate a sender. Traceroutes retain forward and reverse hops and separate signal arrays; unreported signal remains unknown.

The evidence of a reply keeps what the radio answered: its name, its measurements, the radios that it hears with their signals, or its route. For a position, it keeps only that one came. The coordinates stay with the positions, which have their own retention. A reply stays as long as its request, 90 days. A request from before this was stored has no answer, and the page says so.

The page `Requests` of a radio names the physical sender. With two or more, a person has to choose one. It uses the first enabled channel unless another one is chosen. It reviews airtime use before submission, and keeps an uncertain action's body/key after `Back`, another window size, or reauthentication. Dismissing an uncertain confirmation preserves a resumable action. Queue-control review explains that resuming can send every eligible queued request in the application. Readiness and history are read when the page opens and when the window is shown again.

## Optional physical-radio MQTT path

Direct sources add disabled-by-default `mqtt_command_radio` and `mqtt_proxy_enabled` controls. `mqtt_proxy_broker` is an optional approved hostname or host:port; an empty string means no approval. `mqtt_proxy_allow_insecure` is a separate explicit opt-in. Editing a source with enabled command/proxy capabilities requires both administrator and radio-command permission, including disabling those capabilities.

The firmware must report MQTT enabled, encryption enabled, supported native networking or an active approved client proxy, and uplink/downlink enabled for the chosen channel. The source keeps firmware account details only in session memory. The proxy uses a separate clean MQTT session, verified TLS by default, exact scoped topics, bounded queues, and ownership checks before publication or physical writes. It publishes only validated encrypted binary envelopes supplied by the actual firmware. Retained downlinks, plaintext envelopes, arbitrary topics, and generic publish requests are refused.

Downlinks can rebroadcast unrelated broker traffic over local LoRa. These settings neither configure the radio's firmware MQTT module nor alter its channel keys. The observation connector stays read-only. A remote gateway's path remains unproven until its matching reply arrives. No current fixture result establishes production broker or hardware acceptance.

Run the focused command suites with owned PostgreSQL and broker fixtures, then the complete `npm run verify:foundation` gate for milestone closeout. Ordinary unit tests and the compiled-browser runner need no production configurations or radios.

Routine local configuration probes suspend new dispatch and proxy forwarding while keeping an unchanged-policy broker session connected. Bounded queues retain in-flight broker traffic; changed policies discard old queued work. Only already-dispatched requests can use the narrow probe-overlap reply path, with request, source, generation, target, reception, and response-window checks. General ingestion keeps its conservative cache classification.

The owning dispatcher drains received evidence before ending a response period or publishing inactive health. Global maintenance settles lost, superseded, or silent owners as unknown rather than racing a live owner's timely evidence. Source command/proxy authority is checked against the locked saved settings after exact idempotent recovery. Appended schema revision 15 retains full public identifiers in audit; downgrading to an 80-character audit schema refuses retained longer targets instead of truncating them.

## Local radio name

Find a target in the [read-only radio fleet](WORKSPACE.md#radio-fleet). Use its exact BunnyUI ID for management requests. The [OpenAPI contract](../contracts/foundation-openapi.json) lists the request and response fields.

`GET /api/v1/nodes/{id}/management` requires `admin`. It returns stored
availability, the selected source, the latest safe name and revision where
available, and the caller's latest operation ID. A radio qualifies
when its transport, board, firmware build, and role match a
[tested combination](../docs/plans/node-management/implementation.md#tested-radios).
Tests inject fictional combinations. The [firmware simulator](../experiments/firmware-simulator/README.md#verify-a-local-radio-name-change) independently verifies the owner exchange.

An administrator can inspect name access with `GET /api/v1/nodes/{id}/management/enrollment`.
The response identifies the source, whether its profile is qualified, whether the owner
has enrolled it, and a revision for the decision. To allow or remove access, send
`PUT` to that URL with `enabled`, the returned `revision`, and a UUID
`Idempotency-Key` header. The caller needs both `admin` and `radio:command`.
On `owner_enrollment_conflict`, fetch the current state and review the decision again.

Enrollment changes only the installation's access record. It cannot qualify a new
hardware profile or send a packet. Access can be revoked while the source is offline.
Re-enrolling requires a new read from the radio before a name edit.

A deliberate `POST /api/v1/nodes/{id}/management/reads` takes `source_id`.
`POST .../previews` takes `source_id`, `revision`, and `long_name` and returns
the before and after names without contacting the radio. A preview requires
`admin`. Submit the reviewed fields to `POST .../changes` to queue the edit.
Reads and changes require both `admin` and `radio:command` and a UUID
`Idempotency-Key` header. A name can contain up to 24 UTF-8 bytes. The service
rejects blank names, control characters, and unchanged names. A revision is
usable for five minutes in the same installation, generation, and source profile.

Inspect `GET /api/v1/management/operations/{id}` or recover the original receipt
with `GET /api/v1/nodes/{id}/management/operations/by-key/{uuid}`. Only the
original actor with `admin` can read the receipt. The same actor with both
permissions can cancel a queued operation by posting to its `cancel` subresource
with an idempotency key. Readiness and receipt queries transmit nothing.
The service permits one active operation per target and six recent operations
per source per minute. Operations have a deadline of at most 60 seconds, or 150 seconds over the mesh. While
BunnyUI reads the state of the connected radio, a new request is refused with
`owner_connection_busy`, and a queued one waits. A
queued edit also expires with its reviewed reading. Canceling an edit before
dispatch preserves the last verified reading. Receipts follow the shared
command queue's 90-day history retention. Schema revision 30 refuses a
downgrade while management receipts remain, because older versions cannot
decode them. Schema revision 31 refuses a downgrade while it retains enrollment records. A restored installation requires a fresh enrollment.

The source owner checks the pause, identity, generation, profile, enrollment, and caller's
current permissions before each frame. A change waits until ten seconds after the last
transmission of the radio, and the next transmission waits as long after the change. A read
of a connected radio transmits nothing, so it neither waits nor delays another request.
The source owner rereads the complete owner record
before the write, changes only the long name, and verifies the returned owner
record independently. An ambiguous write has an unknown outcome. A deliberate
read can recover the current state. Settings receipts are excluded from legacy
diagnostic lists, details, and cancellation, including message-only access.

A verified read can return `rename_blocked_reason=owner_name_read_only` when a
radio retains an older owner ID. Such a radio would replace that ID while saving
a name. The server blocks preview and apply and keeps the read available.

## Every radio setting

The routes above address the name, in the shape that version 0.1.4 introduced. Each setting,
including the name, also has the same resources under
`/api/v1/nodes/{id}/management/settings/{setting}`: `GET` for the saved reading, `enrollment`,
`reads`, `previews`, and `changes`. An edit takes `value`, which is text for a name and a number
for the other settings. Permissions, revisions, limits, and receipts work as described above.

The server supplies the words for a screen. `form` holds the labels, the hint, the sentence about
the effect of a change, and the choices of a setting that has a list. `reading.text` and
`before_text` say what a value means, and `explanation` gives the reason for a refusal as a
sentence. `settings` in the response for the radio lists the settings that BunnyUI tested on it
or that its owner allowed. Permission for one setting never includes another.

| Setting | Accepted values |
| --- | --- |
| `name` | A Meshtastic name of up to 24 UTF-8 bytes, or a MeshCore name of up to 31. The routes from version 0.1.4 accept only a Meshtastic name. |
| `remote` | The name of a radio that a connected one reaches over the mesh, with the same limits as `name`. A MeshCore repeater can only be read. |
| `display` | 0 to 2,147,483 seconds, and 4,294,967,295 for as long as the firmware allows. A zero selects the firmware default. A radio can store the longest time as 2,147,483, and that counts as the same value. |
| `preset` | 0, 3, 4, 5, 6, or 7: the number of a Meshtastic modem preset. A reading can hold another number, or -1 for custom radio settings, and is then read-only. |
| `restart` | The number of starts from the last reading, plus one. |

A `remote` enrollment also binds the sending radio and the target's public key. Its `note` says what
a request does on the mesh. The refusals that start with `owner_remote_` explain a missing key,
a conflict, a target that has its own connection, and a target that did not answer. A reply counts
only with the target's key and without MQTT. After a change, a lost check is read again up to
three times. The write is never repeated. Each of these requests starts the pause of the sending
radio again. Ordinary commands and app messages can still leave during the exchange.

A change of `preset` or `restart` also needs `confirmation`, the last four characters of the radio's
ID. `form.confirm` holds that text, and `form.recovery` says how to reach the radio again. Without
it the server answers 422 with `owner_confirmation_required`. A restart settles like a display
timeout, when a later connection to the same radio reports at least the requested number of starts.

A change of the display timeout restarts the radio. Its receipt has the state `restarting` until a
later connection reads the complete display section, at least ten seconds after the radio accepted
it. The receipt then becomes `verified`, or `rejected` with `owner_readback_mismatch`. After
three minutes without a reading it becomes `unknown`. A lost check read can be repeated by a
later connection. The write is never repeated. Schema revision 32 refuses a downgrade while it
retains records of any setting other than a Meshtastic name. It returns saved names to the earlier format.
