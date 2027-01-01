# Workflows and screen contracts

All views follow the [design principles](principles.md), use [shared components](components.md), and use the same supported API as external clients. The [chosen design](../2026-12-26-simple-first/index.html) shows the main screens. The states below define behavior beyond the mockup.

## Information architecture and shared context

| Place | Holds |
| --- | --- |
| Map | The map, the list of radios, search, and the page of each radio |
| Messages | Conversations in channels and with single radios |
| Ask | Questions about the mesh, and earlier answers |
| Settings | Connections, alerts, phone app, and account. Its advanced section holds traffic, links, topology, rules, storage, and sharing and access |

Something that needs a person's attention appears where it belongs, and first in the list on the Map place, under `Needs a look`.

### Canonical routes and trailing-panel arbitration

| Route                                     | Purpose                                                                                                              |
| ----------------------------------------- | -------------------------------------------------------------------------------------------------------------------- |
| `/map`, `/topology`, `/traffic`           | Primary time-scoped workspaces sharing filters, time mode/range, and selection                                       |
| `/nodes`, `/nodes/{id}`                   | Full node directory and seven-section node detail                                                                    |
| `/links/{fromNodeId}/{toNodeId}`          | Directional link diagnostics (`fromNodeId` heard by `toNodeId`), with reverse-direction comparison and trace history |
| `/messages`, `/messages/{conversationId}` | Full conversation inbox and thread route                                                                             |
| `/analysis`, `/analysis/{threadId}`       | Expanded Ask mesh investigation workspace                                                                            |
| `/rules`, `/rules/{id}`                   | Rule library, When/If/Then editor, dry-run preview, and versioned run history                                        |
| `/sources`, `/sources/{id}`               | The list of connections, and `/sources/settings` for the forms with every setting and the page of each connection     |
| `/settings/{section}`                     | `networks`, `activity`, `storage`, `integrations`, `access`, `plugins`, and `display`                                |

The routes stay, so bookmarks and links from other tools keep working. `/topology`, `/traffic`, `/rules`, and the settings pages open as a panel or a wide panel, reached from Settings. `/sources` is `Connections`, and `/analysis` is `Ask`.

Only one panel is open. Moving to another place replaces it and keeps the map, the selected radio, unsent messages and questions, and the position in a conversation. The map answers a press on every page. It asks first when text that is not saved would be lost.

Workspace context contains network IDs, protocols, source IDs, connection filters, evidence-type filters, selection type/ID, time mode, time range, and displayed dataset. Share it between Map, Topology, Traffic, Nodes, and Link diagnostics. Settings and rule editors do not silently modify the workspace filters. Deep links serialize non-secret IDs, filters, and ranges; credentials, private message content, and connection tokens never enter URLs. Keep transient panel sizes in local preferences. Back/forward restores meaningful navigation and selection.

The map shows the present, and its pause button freezes it. A past period can be chosen in the expert views, where it is needed. Distinguish Live, Paused, and Historical with visible text whenever the view is not live. Demo data is a property of the dataset, not a time mode, so it appears as a persistent notice banner (`notice.surface`). Live mode shows the last 24 hours by default. Live uses a rolling interval; Paused freezes the presented end time while ingestion continues; Historical fixes both endpoints. Replay and imported observations cannot trigger live actions unless a separately authorized action explicitly permits it. Preserve time context across views. A command aimed at a historically selected node still resolves current capability and identifies that it will operate now.

## First run, sign-in, and access

The [access model](../../architecture/access-model.md) defines the security rules. The interface does this:

- **First run:** an instance without an owner shows only `Set up BunnyUI`. The installer prints a link that carries the setup token, so the steps are the owner account and then `What do you want to connect?`, which already lists the radios nearby. BunnyUI creates the first network by itself. The radio can be added later.
- **Sign-in:** labeled fields work with password managers and allow paste. A failed sign-in does not say which field was wrong.
- **Expired session:** a sign-in dialog opens over the current view. After sign-in, the same person returns to the same view with drafts intact.
- **Settings > Account:** changes the password, and lists the signed-in browsers for an administrator, who can sign out each other one.
- **Settings > Other devices:** joins the tailnet of a person through a link, and shows the address with a QR code. The server sends the title, the sentences, and the link of each step, so `up --tailscale` in the installer says the same. The page for a first radio leads there while there is no address. A sign-in that ended or ends within 14 days adds a mark to `Settings`.
- **Settings > Sharing and access:** lists the keys of programs with their name, what they may do, and when they were last used. A new key appears once, with a copy action. `Remove key` names it in its confirmation. Removed keys and the security events of the past day are in the advanced section.

States: setup token rejected, sign-in rejected, too many attempts, session expired, and an insecure connection notice on plain HTTP.

## Map and topology

The map shows every connection and both protocols. Radios without a position appear in the list with `No position`. Do not invent locations. Selecting a radio opens its page in the panel: when it was last heard, its battery, how it is heard, `Message`, and `Watch`. Its advanced section holds the identity, the signal values, and links to the expert views. Selecting a line shows its sentence, with `Details` for the link in the expert view. Selecting an edge shows the two endpoints, direction, type, reporter/receiver, source, sample window, signal where available, and reverse evidence if any.

Topology includes nodes without positions, separates incompatible protocol networks, and shares selection with the map. Filters do not create links. Without a known link, the graph says so and names what creates one: a radio that hears another one directly, a report of neighbors, or a traced route. Its button opens the radio that was heard last, where the route can be traced. It sends nothing by itself. Topology is an expert view. It offers evidence-type and freshness filters, a structured list, and a paused layout. `Request fresh evidence` first resolves a supported source and command type; show unavailable capability rather than a command that cannot execute.

Both views have these explicit states: no sources with `Add source`; connected sources awaiting their first packet; encrypted traffic arriving with `Encrypted traffic only, no matching channel key` and a direct link to the channel passwords, only when the result holds every packet of the window; no matching observations with `Clear filters`; source disconnected with last known data; missing positions; stale evidence; history gap; permission-limited results; renderer failure with list fallback; and optional basemap unavailable. A selected object outside the current filter remains identified with an explanation and actions to reveal it or clear selection.

## Link diagnostics and traffic

Diagnostics opens a directional evidence detail, not a generic node health dashboard. Start with the receiver/reporter and heard node. Charts separate reported-neighbor SNR from local packet reception and route evidence. Let the user compare the reverse direction only when independent samples exist. A summary states sample count, range, age, and missing coverage. Zero, unavailable, and not observed stay distinct.

Traffic provides packets, after deduplication, and receptions as separately labeled measures. Selecting a packet shows its reception paths and sources. Brushing a chart changes the shared range only through an explicit apply action; date/time inputs offer the same function. Message content obeys permissions and is hidden from shareable fixture examples. Data export is a documented API operation with the same filters and redaction rules.

Traffic states include no observations, filtered empty, duplicate receptions collapsed, partial source coverage, raw detail expired with summaries available, stream interrupted, reconnecting, and snapshot resynchronized. Pausing prevents row movement; resuming offers the count of newly available observations without replacing the selected row unexpectedly.

## Nodes and node detail

The list of radios is part of the Map place and works without the map. Its full view is `/nodes`, reached with `Show all`, and `/nodes/{id}` is the page of one radio.

The list shows the name, one line that says how the radio is heard or what is wrong, and when it was last heard. The full view adds Protocol, Network, Heard by, Position, and Watched as columns or filters. Position reads `Reported`, `Approximate`, `Overridden`, or `None`. Filters include `Without position`, `Watched`, `New since`, and age. `New since` is where discovery results appear.

The page of a radio starts with the facts and actions above. Its details have these sections, in order, each opened when it is wanted:

1. Identity: native ID, network, name history, key changes, and suggested successors.
2. Latest observations from each source.
3. Telemetry: one chart for each metric, with its unit, window, and gaps, plus a table.
4. Position: source, precision, time, history, and an override with `Remove override`.
5. Links, with direction and evidence type.
6. Messages and traceroutes.
7. Capabilities and commands.

Each section has its own loading, empty, stale, denied, and error state.

An identity conflict shows a notice with both keys, when each was seen, and `Review identity`. Until it is reviewed, direct messages, administration, and automation to that node are unavailable, with that reason. `Link to earlier node` shows what will move: watched state, rules, and virtual-node bindings. `Unlink` reverses it.

`Watch node` is the only user marking. A favorite flag read from a radio appears as `Favorite on` followed by the source name.

## Traceroutes

`Send traceroute over radio` or `Send traceroute over MQTT` opens a short review: target, sending source, channel, hop limit, and the earliest permitted send time. Only eligible sources are listed, and one is preselected. Sending creates a command record.

A result shows the forward and return paths as two ordered lists. Each hop shows the node, the SNR into that hop, `over MQTT`, or `Signal unknown`, and `1 unknown radio` for a relay without a name. A missing return path reads `The way back is unknown.` Selecting a result highlights its hops on the map with the traceroute line pattern. Hops without positions are listed, not drawn.

Node detail and link diagnostics show trace history with the time, source, and outcome, and offer `Compare routes`. The [packet view](../features/packet-view.md) has the details.

States: never traced, queued, waiting for a reply, rate limited with the next permitted time, completed, no response, unsupported, and outcome unknown.

## Commands and conversations

Start supported actions from the selected node or source. Show operation, target identity/network, chosen source/path, and relevant parameters. Sending creates a durable command record immediately and keeps it inspectable after leaving the view. Do not show a success checkmark when only queued or broker-accepted. Unknown outcome stays unknown and warns against an unexamined repeat; a permitted retry participates in the coordinator's idempotency policy.

### Messages

Messages lists channel and direct conversations for each network, with the last message, its time, and the number of new messages. Its full route is `/messages/{conversationId}`. Read state is stored on the server, so it matches across devices.

- A conversation shows messages in time order. One message heard by several sources appears once, with `Heard by` and the number of sources.
- `Sent` never becomes `Delivered` without an acknowledgment.
- The composer names the destination, and the sending source when there are several. It counts bytes, not characters, and mentions the space when it is nearly used. Drafts are kept for each conversation. `Send` states why it is unavailable when no path exists.
- Replies and tapbacks appear only where the protocol and source support them.
- MeshCore channel sender names appear as claimed names.
- `Delete message` and `Delete conversation` state what is removed and that backups expire later.

The [message page](../features/messages.md) implements this for Meshtastic.

States: no conversations, no permission to read content, content not stored for this channel, content expired, source disconnected, send blocked, and outcome unknown.

Conversation details share the command progress primitive and actual channel/DM capability. A source selector explains eligible paths. Disable unavailable operations with an accessible reason. Keep unsent drafts while navigating and ask about discarding only when data would be lost. Destructive configuration and device changes require operation-specific review; routine local selection and filtering do not.

## Automation rules

Most people meet rules as **alerts**, in `Settings > Alerts`: a short list of switches, on from the start as the [defaults](principles.md#3-defaults-that-work) say, and `Make your own`, which asks which radio and what happens. The full editor is an expert view. Both write the same rules, and an alert that was changed in the editor stays in the list.

The expert view lists enabled state, name, scope, trigger, recent result, and next scheduled run where applicable. Templates and custom rules enter the same editor. The editor uses readable When, If, and Then groups, with source selection, cooldown, response caps, priority, retries, loop suppression, and historical/retained-input eligibility visible in advanced details.

Enabling a rule that transmits or deletes opens a review with the estimated sends per day or the number of affected records, and the airtime budget it will use.

The editor starts as a draft and keeps one filled primary action at a time: `Save draft` while unsaved edits exist, or `Enable rule` once a valid draft is saved and disabled (`Disable rule` uses a neutral secondary button). Validation runs automatically on `Save draft`, `Preview rule`, and before `Enable rule` (backed by the `/validate` API endpoint), displaying syntax, capability, and policy issues inline without requiring a fourth competing header button. `Preview rule` is a secondary action that evaluates deterministic recorded/fixture inputs without side effects and shows matches, skips, source choice, expected action, and budget checks. Existing active versions remain authoritative until a validated revision is enabled. Run history links to the exact rule version and command IDs.

States include draft, invalid, ready, enabled, paused, pending deployment, capability unavailable, rate-limited, no matches, skipped by cooldown, replay suppressed, and action outcome unknown. Source loss does not create a false successful run or silently remove visibility of targets.

## Networks and channels

In the interface, a logical network is a `Mesh group`. The forms by hand let the person choose or create one, and say that it exists only in BunnyUI.

A channel has a name and a write-only key, which the interface calls `Channel password`, shown as `Password saved` or `No password`. A packet that BunnyUI cannot decode shows `Encrypted, no matching key`. Each channel has a `Store message text` setting.

Moving a source to another network states that existing observations stay in the old network and only new ones use the new network.

`Command radio` selects the connected radio that sends commands to nodes heard only through MQTT. Its review names the radio, states that every outgoing command also transmits on the local mesh, warns when channel downlink is enabled on a shared channel (because firmware rebroadcasts incoming broker traffic on downlinked channels over local RF), and lists each requirement as met, missing, or unknown. The default is `None selected`.

## Sources and remote nodes

`Settings > Connections` lists each connection with its state and `Add a connection`. Adding one is a guided setup: how the radio connects, whether the radio that BunnyUI found is the right one, the connection itself, and the result. BunnyUI checks without transmitting, reads the identity and the abilities of the radio, and saves only after the person confirms the radio. Device names, speeds, addresses, and time limits are filled in and stay in the advanced section.

To look for a radio, BunnyUI reads only what the operator allowed: the listed serial devices, a Bluetooth scan, or the local network. It never opens a radio that another program uses. If nothing is found, the step says what to check and offers the advanced fields. Physical identity verification remains separate from display names. Show each source's collection, control, and virtual-node capabilities independently.

MQTT enrollment configures an MQTT source and network, then discovers or watches native node identities. A watched node can remain visible without a command path. Attaching TCP is another verified source for an existing identity, not proof that two matching names are the same node. Secrets have configured/not-configured status and write-only replacement controls.

The [implemented MQTT source contract](../features/mqtt-sources.md) saves new sources disabled before checking their saved revision. Connection checks verify subscription, not radio access. It defines replacement clearing, revision conflicts, queued enrollment, latest collected metadata, and display-only position overrides. Historical views preserve their original cutoff when an override is queued now.

A Meshtastic radio with firmware older than 2.8 stops validation with `Firmware 2.8 or later is required` and the version found. A radio with MQTT on and MQTT encryption off shows `Direct messages are readable on the broker`.

Before connecting to a Meshtastic radio over TCP, the step states that any other client of that radio will be disconnected. Repeated disconnections from the other side show `Contended`, with the suggestion to connect other apps through the virtual node.

MeshCore client/companion and repeater interfaces have distinct forms and capability explanations. A companion form asks for confirmation before BunnyUI reads the radio's message queue, because other apps will no longer receive those messages. A repeater login states that it transmits and adds an entry to the repeater's access list. A repeater reads `Status only` until packet logging is detected. A serial repeater CLI does not imply a companion packet stream or Meshtastic virtual-node compatibility. Source states include validating, connected, reconnecting, contended, identity mismatch, unavailable capability, credential rejected, permission denied, and paused collection. Retain the last observation timestamp independently of connection state.

## Virtual nodes and Tailscale

The [virtual node section](../features/virtual-nodes.md) on the `Phone app` page is implemented for loopback, the local network, a tailnet address of the host, and [names in Tailscale](../features/virtual-nodes.md#names-in-tailscale).

Virtual-node detail belongs to its source and includes native protocol compatibility, client sessions, cached replay state, supported controls, the local endpoint if enabled, and its name in Tailscale. The full DNS name is displayed and copyable, because short-name resolution depends on the client configuration. See the [integration architecture](../../architecture/tailscale-integration.md).

1. Turn on the virtual node, and choose `Add Tailscale name`.
2. Read who can connect, and enter a label that is independent of the radio's display name.
3. BunnyUI adds the device and shows the name that Tailscale reports, never one that it built itself.
4. Copy the name into the app. The time of the last app that connected is the only proof that a phone can.

Show each fact on its own: the state, the full name and port, the connection to Tailscale, the port, the last app, and the last report. Do not reduce them to one green online dot. Each problem says what to do next.

A name change shows the old and the new name side by side, and both work. Deleting the old name before an app has used the new one needs a warning. Deleting a name leaves observation collection intact, and never touches a device that BunnyUI did not add.

The Tailscale token has its own page below `Phone app`, because a name needs it. It moves to `Settings > Integrations` when the first integration needs that page.

## Collection health and attention

While every connection works, the heading of the Map place says how many radios were heard. When a connection of the person's own stops, the connection notice appears at the top of every panel and leads to the fix. A stopped connection must not look like a quiet mesh.

`Needs a look` is the first group in the list on the Map place. It holds current problems and alerts: a source is down, storage is near its limit, a rule failed, an identity needs review, or a rule raised a notification, such as a silent node or a low battery. Each item names the object, the time, and one next action. Items close when the condition clears or when they are dismissed. Before the first read, and after a failed one, the list says so. It says that nothing needs a look only after a read found nothing. The one thing sent outside the app is a phone push that says a [scheduled summary](../features/scheduled-summaries.md#delivery) is ready, without its text. No other item is sent outside the app in the first release.

## Settings and cross-cutting states

The first level has `Connections`, `Alerts`, `Phone app`, and `Account`. The pages below belong in the advanced section. A setting moves up only if most people change it.

| Page         | Contents                                                                                                                  |
| ------------ | ------------------------------------------------------------------------------------------------------------------------- |
| Networks     | Networks, channels, keys, and command radios                                                                              |
| Activity     | Commands, configuration operations, and the audit log, with filters and detail                                            |
| Storage      | Used space and limit, growth estimate, oldest detail, summary coverage, gaps, and the last backup or `No backup recorded` |
| Integrations | Tailscale, model provider, weather, and basemap, with the external host each one contacts                                 |
| Access       | Credentials, sessions, and password                                                                                       |
| Plugins      | ID, version, compatibility, permissions, state, and last error                                                            |
| Display      | Units, clock format, timezone, freshness, and density                                                                     |

`Export` in Traffic opens the filters, format, estimated rows, and a statement of the locations and message text it includes. The export runs as a job and appears in Activity. `Save view` stores filters, time mode, and layers under a name. Traffic also offers `Compare sources` and a reception quality distribution.

Settings groups storage/retention, integrations, access, plugins, and display. Retention shows requested policy and actual coverage separately; preview effects before reducing a limit. Plugin settings use registered forms and declared permissions. Read-only viewers can inspect permitted configuration and see why mutation is unavailable.

Authentication required, session expired, permission denied, service unavailable, and offline browser states offer a clear next action. Local draft preservation must not expose secrets or private content to another user. API errors are translated into meaningful inline copy while retaining a non-secret diagnostic ID. Operational details belong in expandable diagnostics when useful, not in every routine flow.
