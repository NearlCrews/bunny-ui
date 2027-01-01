# BunnyUI project plan

Status: requirements and decisions updated December 25, 2026. The [delivery plan](2026-12-23-architecture-and-delivery.md#delivery-milestones-and-exit-criteria) holds the order of the milestones, and the handoff names the present task. The choice of a device that observes MeshCore traffic remains open under its documented fixture default. Open decisions keep their working defaults and blocking delivery row.

## Confirmed brief

Build BunnyUI as a standalone replacement with an emphasis on visualizing the mesh, observed traffic, useful statistics, link strength, node data collection, automated traceroutes, and automated responses. Retain serial, Bluetooth, TCP, and Meshtastic virtual-node functionality. Use a modular architecture with maintainable plugin contracts, modern quality tooling, a polished interface, and portable Docker deployment. Research current technologies before choosing them.

The owner has no language preference. The planning process should resolve requirements before application scaffolding.

The owner confirmed Meshtastic with direct MQTT ingestion and a MeshCore layer, private LAN and Tailscale access, a map-first workspace with topology available, and an API for every application capability.

The default workspace must unify all observable nodes and traffic, including unmanaged nodes and remote nodes enrolled through MQTT. The owner has remote installations that expose TCP and MQTT but no direct local-network or physical-radio access. Support MeshCore clients and repeaters, target the current Linux Docker host, and include both the named automation features and a general rule builder. Support remote commands where a verified, authorized command path exists. Retain 90 days of detailed observations, long-term summary statistics, and configurable disk limits. The [radio command](../architecture/radio-commands.md) and [access](../architecture/access-model.md) contracts cover per-operation capabilities and accounts.

Meshtastic Neighbor Info is a confirmed requirement for discovering direct links. The owner selected BunnyUI as the final application name, with `bunny-ui` as the project folder and machine-readable slug.

## Existing evidence

The December 22 MeshMonitor review found three serial sources and one Bluetooth source. All four have virtual nodes configured. These are dated observations; future integration must refresh identity and connection status.

Observed workflows include node inspection, maps, cross-source links, messaging, traceroutes, neighbor information, telemetry, and configuration. Raw request totals are poor popularity measures because monitoring and unattended browser polling dominate. Recent browsing is also biased toward Bluetooth setup.

The detailed source review remains a private operational record. It contains no credentials or message bodies. Do not import the operational database into this repository.

## Decision register

| Decision | Status | Options or next evidence |
| --- | --- | --- |
| Standalone application | Confirmed | BunnyUI runs on its own at every stage. It never reads from MeshMonitor, its virtual nodes, or its database, including for tests. |
| Meshtastic firmware | Confirmed | All of the owner's radios run 2.8 or later, so that is the minimum for a connected radio. Observed nodes can run any version. |
| Implementation freedom | Confirmed | Optimize for outcomes. Existing tools, forwarding chains, bridge containers, and process layouts may be replaced. Preserve agreed workflows and external client contracts, not internal wiring or incidental quirks. |
| App name | Confirmed | BunnyUI, selected by the owner on December 23 to replace the earlier working name. |
| Logo direction | Confirmed | Relay Rabbit, concept 1 in the [branding reference](../design/branding/README.md), selected by the owner on December 23. Final vector and application icon assets remain to be prepared. |
| Project folder and slug | Confirmed | `~/src/bunny-ui`, with `bunny-ui` as the machine-readable project slug. |
| Protocol scope | Confirmed | Meshtastic with direct MQTT ingestion and a MeshCore visualization layer. Distinguish MQTT ingress from radio traffic that originated on MQTT. |
| Access | Confirmed | Private LAN and Tailscale access. |
| Native named virtual-node access | Confirmed requirement | Stable per-node names through a native Tailscale integration. The M5c comparison selected one embedded `tsnet` device per name. See the [selection limits](../architecture/tailscale-integration.md#selection-limits). |
| AI mesh analysis | Confirmed requirement | Ask questions about current observations, explain history/patterns, and investigate weather context. OpenRouter is the provider, with Claude Sonnet 5.6 as the default model and GPT-6.2 Sol as the alternative. Both passed the evaluation with fictional data. See the M6 result and the mesh analysis architecture. |
| AI export policy and budgets | Decided December 25, 2026 | `Ask mesh` sends only calculated facts with aliases, and no message text, real names, node IDs, keys, or positions. Scheduled summaries may send the stored text of a channel after an administrator turns on sharing for that channel, and the text of direct messages with a separate switch. Every request refuses providers that keep or train on data. The model evaluation of milestone 6 may spend at most 25 USD on fictional data, and summaries have their own limit of 5 USD a month. The first question, summary, or weather request about real data needs the owner's permission. See the M6 brief and [scheduled summaries](../design/features/scheduled-summaries.md#decisions). |
| Account model | Working default | One owner with scoped API credentials. See the [access model](../architecture/access-model.md). |
| Primary visualization | Confirmed | Unified geographic map of all observations first, topology available as another view. Managed-source and single-node views are optional filters, not the navigation model. |
| Direct-link discovery | Confirmed | Ingest Meshtastic Neighbor Info from connected radios and MQTT as reported directional link evidence, with signal and freshness where available. |
| Remote-node enrollment | Confirmed | Add remote MQTT nodes without LAN or direct radio access; accept remote TCP connections when reachable from the server. Preserve multiple observation paths for the same identity. |
| Web JavaScript budgets | Owner approved December 24 and 25, 2026 | Total 2,770,000 bytes and initial 224,000 bytes for M6, raised from 2,670,000 and 220,000; lazy node details 50,000 bytes and 16,000 gzip beyond the initial graph. The initial gzip limit of 80,000 and the renderer ceilings remain unchanged. The total may reach 2,830,000 bytes during milestone 6a (December 26, 2026). At its end it is 2,715,734 bytes. The owner set the total back to 2,770,000 on December 27, 2026. The owner raised it to 2,800,000 on December 28, 2026, for the work after the acceptance of milestone 6a, and on the same day to 2,830,000 for milestone 6b. On December 30, 2026, the owner approved 2,845,000 bytes in total for node management, with the same initial and per-feature limits. On December 31, 2026, the owner approved 2,880,000 bytes in total for the message improvements, and raised it to 2,950,000 bytes on January 1, 2027, when their measured total was 2,940,039 bytes. The initial and per-feature limits stay the same. Milestones 6b and 6c each still need a measurement before their screens start, and a new decision if the limit is too small. See the bounded approval and accepted M4a measurements, and the M5b decision. |
| API coverage | Confirmed | Every capability has a documented API; UI and external clients use the same application contracts. See the API requirements. |
| MeshCore collection | Confirmed | Support client/companion and repeater sources, with the observations and controls each source actually exposes. Observe traffic with both a companion radio and a repeater build with packet logging. |
| Remote commands | Confirmed | Send supported messages and commands through verified, authorized paths. Expose unsupported operations and distinguish broker acceptance, transmission, and radio response. |
| LoRa-only remote access | Confirmed requirement | The remote node has useful LoRa coverage but no MQTT/TCP and weak Bluetooth, as reported by the owner on December 23. Support observation and supported remote operations through a connected physical gateway. Phones always connect to stable named BunnyUI endpoints, with USB/Bluetooth/TCP/LoRa routing abstracted by the app. Verify a faithful compatible-client session profile for that radio before claiming complete endpoint support; preserve the actual physical sender and expose unsupported capabilities honestly. |
| RF remote-access test pair | Owner selected | The owner selected a USB gateway and a remote LoRa node for acceptance. The owner's report names an already authorized administration key. The gateway identity and configuration were verified during the serial acceptance window; Direct messages, a traceroute, and information requests later reached the remote node through that gateway over LoRa, as the 5a owner steps record. The administration key remains an owner report that no test used. The observation-only window does not authorize later commands or deployment interruptions. |
| Physical Bluetooth acceptance | Completed within owner-authorized scope | Fresh protected backups preceded temporary Wi-Fi disablement. The collector passed live verification, periodic probing, unreserved-device refusal, SIGKILL replacement, and controlled link-drop recovery. All 38 original configuration fields and the healthy serial bridge were restored. See the current closeout. No permanent deployment or later RF command scope is implied. |
| Sender of remote commands | Confirmed | A physical radio that BunnyUI is connected to. No software identity on the mesh. See [radio commands](../architecture/radio-commands.md#commands-to-nodes-reachable-only-through-mqtt). |
| Alerts | Confirmed, changed December 25, 2026 | Attention items in the app. The one thing sent outside is a phone push that says a summary is ready, without summary text, a name, or a channel, to a device that the owner turned on. No other item is sent outside the app in the first release. |
| Deployment targets | Confirmed | Current Linux Docker host only initially. |
| Retention | Confirmed | 90 days of detailed observations, long-term summary statistics, and configurable disk limits. |
| Scale and disk sizing | Measuring | The MQTT result records decode coverage, storage growth, worker drain, and the earlier four-collector/two-check trial. The direct result adds a bounded five-collector/two-check mixed trial under 1 GiB with no swap. This replaces the rejected provisional 512 MiB budget, not a sustained-capacity measurement. Reassess MeshCore and retention growth before cutover. |
| Automation feature set | Confirmed | Scheduled and event-driven traceroutes, node discovery, automated responses, and a general rule builder in the first release. |
| Automation templates and policy | Working default | All templates are installed disabled, within the [transmission limits](../architecture/radio-commands.md#firmware-limits). Use enabled MeshMonitor built-ins as examples. Preserve per-source differences and make targeting, response selection, pacing, and run outcomes explicit. Cadences are reference values, not accepted BunnyUI defaults. |
| Messaging and virtual-node behavior | Working default | Inbox with channel and direct conversations. Virtual nodes deny administration by default. See the [virtual-node contract](../architecture/virtual-node.md). |
| Plugins | Decided December 25, 2026 | The first release supports source plugins only: trusted, explicitly installed packages, loaded at restart or build time. Plugins for adapters, rules, analytics, and UI panels are not built. Third-party isolation needs its own design. |
| MeshCore transmissions | Decided December 25, 2026 | The first release observes MeshCore and does not transmit to it: no messages, requests, or repeater logins. |
| Designed pages that were never built | Decided December 25, 2026 | Networks, Activity, Integrations, and Display, and the link and node detail routes stay unbuilt in the first release. Their controls stay where they are now, and a new password needs the local recovery command. |
| Remaining milestones | Decided December 25, 2026 | 6b scheduled summaries, 6c phone access and push, 7a unattended deployment, and 7b cutover, in that order after milestone 6. Phone push is in 6c, not in 6b. The [delivery plan](2026-12-23-architecture-and-delivery.md#milestone-review-and-fix-gate) lists their reviews. |
| History and migration | Working default | Begin fresh. No MeshMonitor importer is planned. |
| Internet dependence | Confirmed | The app works without internet except for map tiles, weather, cloud analysis, and phone push. The owner accepted online map tiles, with a built-in `No basemap` fallback. |
| Visual direction | Changed December 26, 2026 | After the first test, the owner found the interface too busy and chose a simpler one: the map fills the window, one floating panel holds everything else, setup is guided, defaults are sensible, and details stay in a collapsed section. The [design principles](../design/system/principles.md) define it for the whole project, and the owner approved them on the same day. This replaces the Signal Studio workspace with the previous evidence drawer. |
| Milestone review and fix gate | Confirmed | Before every milestone transition, complete the independent reviews listed for that milestone, fix every confirmed high and medium defect, record the remaining lows, and pass the applicable verification. Blocked reviews, required fixes, or acceptance checks keep the milestone open. See the [delivery gate](2026-12-23-architecture-and-delivery.md#milestone-review-and-fix-gate). |
| Stack and database | Implemented baseline | Svelte/TypeScript UI, Python/FastAPI services, and PostgreSQL. Milestone 0 compatibility checks passed; milestones 1 and 2 use reproducible locks, fixture verification, and reviewed visualization contracts. Later protocol/provider choices retain their documented gates. |

Questions should be answered in small rounds. Do not turn this register into a single exhaustive questionnaire.

### Owner decisions still needed

The six questions raised on December 23, 2026, are answered in the register. These choices remain. Each has a default that applies while it is undecided. The briefs of milestones 6b, 6c, 7a, and 7b list the further decisions that each one needs before it starts.

| Question | Needed before | If undecided |
| --- | --- | --- |
| Existing broker selected by the owner. Two bounded TLS checks using saved Meshtastic settings passed with distinct temporary test client IDs and are stopped. A dedicated subscribe-only login and the existing account's ACL remain unverified. | 7b | Keep acceptance reproducible with the isolated broker. Configure and verify dedicated account permissions before sustained activation; keep operational settings and captures private. |
| Which device observes MeshCore traffic: a companion radio, a repeater with the packet-logging build, or none in the first release? Milestone 3c closed on fixtures. | 7b | A stock repeater gives status only, so BunnyUI shows no MeshCore traffic. |
| Which connected radio is the command radio for MQTT-only nodes? Milestone 4a closed on fixtures. | 7b | Those nodes are observation only. |
| Do messages to nodes that only MQTT reaches belong to the first release? Milestone 5b left them out. | 7b | They are not offered. Diagnostics through a command radio stay. |
| Which license applies to the application? Vendored protocol definitions include GPLv3 sources. | Any push, image, or release | Nothing is distributed. |

## Proposed domain and module boundaries

These boundaries are a design proposal. The architecture proposal defines the working layout, languages, and processes.

| Module | Responsibility | Boundary |
| --- | --- | --- |
| Protocol and transport adapters | Serial, BLE, TCP, protocol decoding, connection lifecycle, and device capabilities | Emit normalized observations and accept explicit commands. No UI or analytics logic. |
| Ingestion | Timestamps, source provenance, validation, duplicate handling, and bounded buffering | Preserve each reception even when logical packets are deduplicated. |
| Node catalog | Protocol-scoped identity, names, capabilities, position history, and per-source state | Avoid merging different protocols or changing identities based only on names. |
| Link evidence and analytics | Reception metrics, directional links, route evidence, time windows, and aggregate statistics | Every result retains evidence type, source, sample window, and freshness. |
| Mesh analysis and weather | Typed evidence queries, deterministic comparisons, weather provenance, and model-assisted explanation | Models consume authorized minimized facts and return cited proposals; no direct radio or database access. |
| Storage | Migrations, ingestion writes, queries, retention, export, and backup | Repositories expose contracts; feature plugins do not couple to table layouts. |
| Commands and automation | Durable scheduling, conditions, priorities, transmission budgets, retries, and outcomes | One coordinated command path per radio; rule actions do not bypass it. |
| Virtual-node service | Mobile-client compatibility, configuration replay, message forwarding, and client lifecycle | Separate client sessions from upstream physical radio ownership. |
| API and live events | Complete capability coverage, versioned contracts, authorization, snapshots, deltas, and resynchronization | Browser code and external clients consume the same supported contracts rather than database or SDK internals. |
| Visualization and design system | Geographic map, topology, traffic timeline, node inspector, charts, and interaction primitives | Shared selection, source filters, and time range across views. |
| Plugin host | Manifests, compatibility, lifecycle, capabilities, and failure reporting | Enforce declared contracts; decide isolation before accepting untrusted code. |

Start with a small number of deployable components and modular internal boundaries. A plugin boundary does not automatically require a separate container or microservice. Hardware-facing connectors may need a separate process to support host access and remote collectors.

### Confirmed workspace and protocol presentation

The geographic map is the landing workspace. Topology is an available view using the same selected node, source filters, protocol layers, and time window. It does not need to occupy half the screen by default. Traffic history and link evidence should be inspectable without losing map context.

The initial scope is all configured observation sources together. A viewer can narrow it to a source, network, protocol, connection, evidence type, node, watched set, or time window. Nodes that cannot be administered still contribute to the map, topology, traffic statistics, and historical evidence. Nodes without a usable position remain available in lists, topology, and statistics rather than receiving fabricated map coordinates.

Remote MQTT enrollment is a normal source workflow: configure an MQTT source and its network, then discover nodes or explicitly track an identity or gateway from that source. Retain the node even when no direct TCP connection is available. Where remote TCP is reachable, attach it as another source with its own capabilities and observation provenance. See the [unified observation model](../architecture/unified-observation-model.md).

Meshtastic RF, Meshtastic MQTT, and MeshCore can be displayed together, but their identities, observations, and link evidence remain distinguishable. Co-location or a common display name does not establish a radio link or a route across protocols. An MQTT gateway path must not be drawn as a confirmed RF edge. Inter-protocol message bridging is not yet requested.

Use Meshtastic Neighbor Info as a primary topology input, rather than requiring a traceroute for every visible link. Keep reporting-node SNR separate from the outer packet's receiver metadata, and retain directional and historical evidence. Remote MQTT reports can describe direct links around a remote node without making those nodes local RF neighbors. See the [Neighbor Info requirements](../architecture/neighbor-info.md).

The MeshCore layer must support client/companion and repeater source types and report the capabilities of each. A repeater serial CLI and a companion radio API are different interfaces; the plan must not promise companion packet streams from the MeshCore repeater merely because it has a USB connection. The owner approved a packet-logging repeater build as an observer type. Do not change the MeshCore repeater's firmware or role until the owner confirms that specific device.

### Automation and rule builder

The owner requested a general rule builder in addition to convenient built-in-style templates. Use one execution engine and shared action contracts for both. A template is an editable rule preset, not an independent scheduler with duplicate domain logic.

The initial reference inspection found no custom MeshMonitor automation definitions. Its per-source built-ins include test/ping tapbacks, remote statistics polling, time sync, key maintenance, distance cleanup, and remote traceroutes, plus global enrichment. The reference automation review records selected settings and the distinction between configured intervals and actual per-node execution.

Rules need explicit event or schedule triggers, source/network/target selectors, conditions, action parameters, cooldowns, response caps, priorities, retry limits, dry runs, and execution history. Support protocol-capability checks and explain skipped or blocked actions. A request being queued is different from a radio reply being received.

Unified observation means several sources can report the same logical message. Separate per-reception analytics from action evaluation, and make response-source selection explicit so duplicate observations do not unintentionally multiply replies. Historical imports, replay, retained MQTT messages, and ordinary live observations must be distinguishable to rules. Capture whether an input came from an automation to support loop suppression.

Default visibility and history retention must remain independent of transmission or cleanup eligibility. In particular, an old distance-delete setting is not a reason to remove remote nodes from the unified view or their statistical history.

### API requirements

The API covers data retrieval, live observations, statistics, collection configuration, diagnostics and command outcomes, automation configuration and history, messages, virtual-node management, plugin capabilities, health, and operational settings. UI-only functionality must not conceal a missing backend capability. Authentication and permissions apply consistently to browser and external API use.

The [API requirements](../architecture/api-requirements.md) define the contract rules. HTTP with OpenAPI and server-sent events with documented schemas is the current proposal, pending framework and tooling compatibility checks. This does not require running an internal message broker.

## Data correctness requirements

- Distinguish local receive time, device-reported packet time, ingestion time, and derived-data time.
- Keep source, protocol, RF settings when known, connection type, MQTT-bridge origin (`via_mqtt`), and reception quality attached to observations.
- A reception's RSSI and SNR describe the link into its receiver. They are not an end-to-end route strength measurement. Traceroute hop data, when available, is separate directional evidence.
- Do not compare observations across incompatible radio settings without exposing the context.
- Distinguish directly heard neighbors, reported neighbor information, successful traceroutes, and inferred or historical relationships.
- Observe traffic without claiming to see the entire mesh. Preserve gaps, unknown payloads, and unavailable metrics.
- Derive reception counts and unique logical packet counts separately, with a documented collision-aware identity and deduplication policy.
- Aggregate statistics must include the sample count and window. Missing observations are not zero-valued measurements.
- Reprocessing retained observations should rebuild derived statistics deterministically within a versioned interpretation of the protocol.

## Delivery sequence

Milestones are defined only in the [architecture and delivery proposal](2026-12-23-architecture-and-delivery.md#delivery-milestones-and-exit-criteria), together with the requirement coverage table and the main risks.

## Quality and design acceptance

- Use current stable, maintained dependencies after compatibility checks. Record versions and sources, then lock the implementation environment.
- Expose reproducible formatting, linting, type-checking, unit/integration testing, build, dependency audit, boundary, and browser commands appropriate to the selected languages.
- Use deterministic replay fixtures for duplicate packets, out-of-order observations, radio reconnects, stale routes, unavailable telemetry, and automation retries.
- Enforce documented dependency direction and a plugin contract compatibility test. Plugin failure must be observable and must not silently stop collection.
- Verify API coverage for each delivered capability, including external-client use, permissions, pagination, command lifecycle, and live-event resynchronization. The UI must not require private service shortcuts to function.
- Prove that an MQTT-only remote node appears in the unified workspace and API without LAN or physical-radio access, and that a second observation path does not silently create an extra identity or trigger a duplicate response.
- Exercise client/companion and repeater MeshCore source capabilities separately; unsupported operations must be explained consistently in the UI, API, and rule builder.
- Ingest a Neighbor Info report through both radio and MQTT paths, preserve its reported direct links and receiver-specific SNR, and avoid duplicating logical evidence or fabricating reciprocal links.
- Validate WebGL rendering and interaction in real browsers, including supported phone sizes, keyboard access, reduced motion, loading, empty, disconnected, and error states.
- Establish a deliberate token system for color, type, spacing, density, motion, and chart semantics. Validate contrast and avoid relying on color alone.
- Benchmark rendering, event-to-display latency, ingestion, query latency, and storage growth against agreed dataset and hardware targets. Set budgets after the discovery decisions and measurements.
- Use persistent volumes, explicit migrations, backup/restore validation, reproducible multi-stage images, and hardware access limited to the connector that requires it.
- Do not claim Docker alone makes USB or Bluetooth portable across operating systems. Validate the host connector path on each supported target.

The owner accepted remote commands, the retention proposal, and the dark workspace with an evidence drawer on December 23. A simpler interface replaced that workspace on December 26. The [architecture and delivery proposal](2026-12-23-architecture-and-delivery.md) defines the recommended stack, extension model, data flow, implementation gates, and working defaults for remaining details. The [design reference](../design/system/README.md) makes the visual direction reusable. Native named virtual-node access is specified in the [Tailscale integration design](../architecture/tailscale-integration.md). AI mesh Q&A, history/pattern analysis, and weather context are specified in the [mesh analysis architecture](../architecture/mesh-analysis.md) and [Ask mesh feature design](../design/features/mesh-analysis.md). Technical compatibility decisions should be resolved with evidence rather than additional language-selection questions.
