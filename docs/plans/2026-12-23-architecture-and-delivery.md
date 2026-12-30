# BunnyUI architecture and delivery proposal

Prepared December 23, 2026, and revised the same day after a design review. The product requirements below are confirmed. Stack, deployment decomposition, and working defaults are engineering proposals subject to the compatibility gates described here. The milestone 0 compatibility checks and milestones 1 and 2 have passed verification and independent review. The foundation and unified visualization records distinguish tested fixture behavior from later scope. MQTT ingestion (M3a) and direct serial/Bluetooth/TCP ingestion (M3b) have since passed synthetic acceptance. The current closeout records the gateway radio serial acceptance and subsequent corrections. Host-reserved Bluetooth recovery passed private-daemon tests and real the gateway radio collection, periodic probing, SIGKILL replacement, and controlled disconnect/reconnect acceptance. the gateway radio's original configuration and healthy serial bridge were restored. M3b is complete. M3c is complete under isolated MeshCore acceptance, with all six reviews, confirmed corrections, fresh complete verification, and mixed-source resource acceptance closed. M3d retention is complete under owned synthetic acceptance, with all six reports, confirmed corrections, measured budgets, and fresh complete verification closed. M4a manual commands is complete under owned synthetic acceptance after six independent reviews, all confirmed corrections, and fresh full verification.

The owner explicitly clarified that outcomes take precedence over existing tools. Bridge services, socat, TCP forwarding, process layouts, SDKs, and proposed language choices can be replaced when a better approach meets the same product and client contracts. Evaluate candidates on correctness, reliability, operational clarity, security, performance, and total maintenance cost. Neither existing deployment familiarity nor an earlier recommendation locks the design.

## Confirmed outcome

BunnyUI is a standalone, private LAN/Tailscale application for seeing the combined mesh, its observed traffic, directional link evidence, node data, and history. The geographic map is primary; topology, statistics, messaging, and automation share its selection and filters. Include Meshtastic serial/BLE/TCP, direct MQTT enrollment, MeshCore clients and repeaters, Meshtastic virtual nodes, and a general rule builder. Every feature has a supported API.

Remote nodes remain visible without physical or LAN access. Send supported commands through verified paths; show unavailable operations and actual execution evidence. Retain 90 days of detail, long-term summaries, and configurable disk limits.

On December 26, 2026, the owner replaced the direction with an inspector and an evidence drawer by a simpler one, which the [design principles](../design/system/principles.md) define. The [design system](../design/system/README.md) lists what the application does not follow yet. Milestone 6a delivered that rebuild. Native named access to individual compatible virtual nodes through Tailscale is also confirmed; the [integration design](../architecture/tailscale-integration.md) compares native session listeners with embedded Tailscale, named Services, and supported daemon integration. M5c selected one embedded `tsnet` device per published name.

The owner selected Relay Rabbit, concept 1 in the [branding reference](../design/branding/README.md), as BunnyUI's logo direction. Preparing final vector and application icon assets must preserve the existing semantic tokens and keep branding distinct from mesh evidence and health indicators.

AI-assisted current-mesh questions, historical/pattern analysis, and weather context are confirmed. The [mesh analysis architecture](../architecture/mesh-analysis.md) proposes authorized typed query tools, deterministic analytics, separate weather enrichment, and replaceable model providers. The [Ask mesh design](../design/features/mesh-analysis.md) uses the current panel and linked evidence.

## Recommended stack and tradeoffs

| Component | Recommendation | Reason and tradeoff |
| --- | --- | --- |
| Browser | Svelte 5, TypeScript 6.0, and Vite 8 | Modular interactive UI without a second production web backend. Generate the client contract from the Python API. Move to TypeScript 7.1 when type-aware linting supports it. |
| Geography | MapLibre GL JS 6 | GPU-rendered map with explicit data layers and incremental updates. Use a small renderer adapter rather than coupling domain logic to a framework wrapper. The basemap is a configurable style with a built-in option that needs no network. |
| Topology | Sigma 4 and Graphology | Dedicated graph rendering and graph operations. Lazy-load topology and keep layout work away from the main interaction loop. |
| Backend | Python 3.14, FastAPI, and Pydantic | Current supported radio SDKs and a typed API in the same backend language. Python below 3.15 is a current Meshtastic SDK constraint. |
| SQL and migrations | PostgreSQL 19, SQLAlchemy 2.1, psycopg 3, and Alembic | Concurrent collection, transactional command/rule state, time-partitioned history, and explicit schema migrations. More operational weight than SQLite, but one standard database for the agreed history and worker model. |
| Protocols | Official Meshtastic and MeshCore Python libraries; aiomqtt | Reuse established transport/protocol code behind local contracts. Decode Meshtastic with code generated from the pinned 2.8 protobuf definitions, because the released library predates them. Milestone 0 decides whether the library still supplies the transport and raw frames. Repeater text interfaces and virtual-node compatibility still need separate adapter work. |
| Live UI | Versioned HTTP plus SSE | HTTP handles queries and commands; a resumable event stream updates the workspace. Persist events and publish only authorized projections. |
| Mesh analysis | Bounded Python analysis runner and provider port; OpenRouter as the first adapter candidate | Use tested tool/schema-capable models over minimized evidence, with direct-provider/local alternatives behind the same contract. Select concrete models after task-specific evaluation. |
| Weather context | Independent weather service/cache; Open-Meteo first, NWS for additional US official products | Keep forecast, observation, and reanalysis provenance distinct. Weather data is useful without a model and subject to location-sharing and service-entitlement policy. |
| Quality | Ruff/Pyright/pytest for Python; Biome plus Svelte-specific checks, TypeScript, Vitest, and Playwright for the UI | Match file coverage and behavior rather than requiring one tool to handle every syntax. See the current research for compatibility limitations. |

The [stack verification](../research/2026-12-23-stack-verification.md) records versions and primary sources. These are a proposed baseline; lockfiles, actual image digests, and the exact Python patch follow a clean compatibility spike.

Compared alternatives: an all-TypeScript backend shares types but needs more headless radio proof; a Python backend with SQLite is simpler to start but offers less headroom for concurrent collectors and the durable history/command model. Rust and additional brokers are deferred until a measured requirement warrants another runtime or service.

## Deployment shape

Use one repository and a modular backend, with explicit process roles in Docker Compose:

| Service | Responsibility | Host access |
| --- | --- | --- |
| migrate | One-shot schema migration that runs before the other services start | Internal database access. |
| app | HTTP API, SSE, static frontend assets, and authentication | HTTPS through Tailscale Serve or an existing reverse proxy, bound to loopback by default; no USB or host D-Bus. |
| worker | Ingestion projections, statistics, rule evaluation, schedules, retention, analysis, and weather | Internal service/database access. |
| connectors | Supervise protocol adapters and physical source ownership; dispatch and pace each source's commands; expose configured virtual-node endpoints | Only the serial/BLE mappings required by configured adapters; separate the BLE profile where host D-Bus access is needed. |
| database | Application state, observations, projections, durable work, and migration metadata | Internal network and persistent storage volume. |
| tailscale integration, optional deployment shape | Named virtual-node access through the selected embedded or daemon-based provider | Persistent private state and scoped management; no Docker socket or duplicate physical radio ownership. A separate service is a candidate, not a requirement. |

App, worker, and connectors may share one Python image with different entry points; the frontend is compiled in a build stage. Do not duplicate domain services across images. Reuse the host's existing reverse proxy if appropriate during deployment, without making it a required new service for local development.

Analysis and weather jobs use the existing worker infrastructure with separate queue/concurrency budgets so provider latency cannot stall ingestion, command pacing, or rules. They have no physical device access and no requirement for an additional AI daemon, broker, vector database, or local GPU.

Each source runs in its own process, which is the only owner of that radio connection and its command queue. This contains SDK callbacks and reconnect failures. The [runtime contract](../architecture/runtime-and-operations.md) defines the path between processes, ownership and fencing, buffering during a database outage, and upgrades. Restart behavior, Bluetooth access, and fencing must be proven in the protocol spike. A crash must not start a second owner or allow an old process to continue issuing commands after ownership changes.

The production target is the current Linux Docker host. Do not claim ARM, NAS, Docker Desktop, or distributed-collector support from this plan. Fixture mode uses no physical devices or RF transmissions.

```mermaid
flowchart LR
    R[Local and remote radio adapters] --> I[Ingestion and observations]
    Q[MQTT subscriptions] --> I
    I --> D[(PostgreSQL)]
    D --> W[Projections, statistics, and rules]
    W --> D
    D --> A[HTTP API and live events]
    A --> U[Unified map, topology, and traffic]
    U --> A
    A --> C[Durable command coordinator]
    W --> C
    C --> R
    C --> M[Verified MQTT command paths]
    P[Meshtastic app clients] <--> V[Virtual-node sessions]
    V <--> R
```

This is a responsibility diagram, not a mandate for a separate network hop per box. Virtual-node transmissions use the same source arbitration as API/rule commands; opaque SDK forwarding must not bypass source ownership or become unaccounted-for traffic.

## Module and plugin contracts

Proposed repository organization:

```text
apps/web/                         browser shell and feature modules
backend/src/bunnyui/domain/    identities, observations, links, and commands
backend/src/bunnyui/services/  use cases and transaction boundaries
backend/src/bunnyui/ports/     repository, adapter, clock, and event contracts
backend/src/bunnyui/api/       versioned HTTP and SSE interfaces
backend/src/bunnyui/storage/   PostgreSQL repositories and migrations
backend/src/bunnyui/runtime/   worker and connector composition/lifecycle
plugins/                         first-party adapter and extension packages
contracts/                       exported schemas and generated-client inputs
fixtures/                        sanitized deterministic replay scenarios
deploy/                          Dockerfiles and Compose profiles
docs/                            decisions, operations, and design references
```

Imports point inward to domain/ports; the domain does not import FastAPI, SQLAlchemy, SDKs, or UI code. Composition wires implementations together. Enforce Python import boundaries and frontend dependency rules with tests that include a known-forbidden example.

Plugin kinds are protocol adapters, rule conditions/actions, analytics/enrichment providers, and UI panels/layers. A manifest declares plugin ID/version, compatible contract version, configuration schema, provided capabilities, required permissions, and lifecycle. Use public typed contracts; expose UI contributions through a build-time manifest and shared design primitives.

Initial loading is trusted, explicitly configured packages. Backend changes require a process restart; UI extensions ship with the frontend build. Do not imply that capability declarations sandbox arbitrary code. Third-party installation, hot reload, and an untrusted plugin marketplace require a separate isolation design. This is a working delivery default, not a claim the owner rejected third-party plugins.

## Data model and processing

Keep these concepts separate: logical network, source, native node identity, watched node, reception/delivery observation, logical packet/message, neighbor report, directional link evidence, telemetry sample, traceroute, command path, command attempt, rule version/run, and aggregate bucket.

Analysis adds scoped snapshots, evidence facts/bundles, analysis runs/threads, provider/model configuration revisions, usage reservations, and optional briefings. Weather products retain provider/model, station/grid, valid/issue/acquisition times, spatial association, and observation/forecast/reanalysis type. See the [analysis model and resource limits](../architecture/mesh-analysis.md); these do not replace the authoritative observation model.

Ingestion preserves the protocol/network namespace, receiver/gateway, connection type versus MQTT-bridge origin (`via_mqtt`), ingress time, reported time, raw protocol metadata, and schema version. Derive one logical traffic interpretation while retaining every observed reception. Sender IDs and packet IDs alone are not globally unique. The [observation model](../architecture/unified-observation-model.md#protocol-rules-for-the-model) defines the packet key, first-reception deduplication window, and replay classification for each protocol, authenticity-checked key changes, which receptions prove a direct link, and how encrypted packets are counted. Retained and replayed MQTT data and a radio's cached node data keep their historical status.

Credential-bearing configuration frames and SDK objects must not enter general traffic storage, browser events, fixtures, or logs. Keep necessary credentials in a protected configuration/secret store, redact ordinary API responses, and test the boundary with representative configuration frames.

Neighbor Info is a primary direct-link input. A report from A describing B is A's evidence of hearing B; the report's SNR is different from the outer packet reception. Preserve direction, zero-valued samples, unknown values, freshness, and evidence type. A missing position does not hide a node from topology or statistics. No global confidence number or full-network reachability claim is justified without explicit evidence.

Raw ingestion and its pending projection work commit transactionally. One projector claims committed pending records and marks individual work items complete rather than assuming database identity values equal commit order. Domain processing updates projections, aggregates, and an ordered browser event stream through defined transaction boundaries. PostgreSQL notifications can wake workers; persisted rows remain authoritative if a notification is missed.

A consistent workspace snapshot includes a stream checkpoint for its projection state. SSE resumes after that checkpoint; cursor expiry or projection gaps require a new snapshot. The [event stream contract](../architecture/runtime-and-operations.md#snapshot-and-event-stream) specifies this handshake. Write its contract test before the implementation. Keep high-volume packet/reception events out of the global UI update path when they do not change visible projections.

## Retention and storage pressure

Partition detailed reception, signal, telemetry, and evidence histories by the day on which BunnyUI received them. Preserve reported/event time for queries and chronology, including late arrivals. Deduplication lives in a separate unpartitioned table, and no foreign key points into a partitioned one. The [storage rules](../architecture/runtime-and-operations.md#partitions-identity-and-deduplication) explain why. Index strategy follows a benchmark. Drop/detach only data eligible under the configured 90-day policy and already covered by completed rollups.

Keep explicit node identity, watched targets, current state, rule definitions, and command/audit policy distinct from expiring raw data. Define retention per category in the API; detailed message content follows the detailed-data policy unless the owner changes it. No private message text belongs in long-term statistical summaries.

Maintain hourly and daily statistics with counts, sums, extrema, sample windows, and ingestion coverage. The [rollup contract](../architecture/runtime-and-operations.md#rollup-contract-version-1) fixes their dimensions, because nothing else can be queried after detail expires. Percentiles require a mergeable documented representation or retained histogram, not averages of percentiles. Make rollups retry-safe with durable work identities/checkpoints; finalize late-data handling and compatibility before raw evidence expires. Long-term summaries have no age-based expiry by default, but their disk usage remains visible.

Disk limits apply to measured database/table, WAL, and temporary growth with a documented monitoring method; a database file estimate alone is insufficient. Expose projected storage growth, coverage, rollup lag, and pressure states. Radios cannot be asked to wait, so first stop optional high-volume detail in a documented order, while preserving a clear gap record and operational status. Do not silently erase young details or summaries to satisfy a disk target. The [disk limits](../architecture/runtime-and-operations.md#disk-limits) define the thresholds and the action at each one.

Backups and restore testing are part of delivery. A retention policy is not a backup policy. See [backup and restore](../architecture/runtime-and-operations.md#backup-and-restore). Storage estimates must use encoded records and indexes from the new schema; the current capped MeshMonitor sample is not a full sizing workload.

## Commands and automation

[Radio commands and transmission limits](../architecture/radio-commands.md) is the detailed contract for this section. All command producers, including the API, rules, and virtual-node clients, enter a source-specific arbitration path. Model capability at the operation level: observing MQTT traffic, publishing a supported downlink, requesting a traceroute through a reachable client interface, and remote administration are distinct. The system must not generate an unsupported packet and report it as a command success.

HTTP submission returns a durable command ID. The [outcome table](../architecture/radio-commands.md#command-outcomes) defines each state and the evidence it needs. Broker acknowledgement is its own evidence and does not mean radio transmission or device execution. Check capabilities, source generation, deadline, and relevant authorization again at dispatch.

Use idempotency keys for duplicate client submissions. This prevents duplicate application jobs, not exactly-once execution on an external radio. After a crash during transmission, retain unknown outcome and use action-specific retry policy; do not blindly repeat a potentially completed message or administrative operation.

The general builder produces a versioned declarative rule definition: trigger, scope/target selector, condition tree, actions, cooldown/response policy, and execution constraints. Present a straightforward when/if/then editor with an advanced structured representation. A node graph is optional future UI, not a prerequisite for flexible rules.

Triggers include schedules, live logical messages, newly observed nodes/neighbors, data freshness changes, telemetry thresholds, source health changes, and command outcomes. Conditions use typed fields and explicit comparison/window semantics. Actions include supported diagnostics, message/tapback responses, collection requests, metadata enrichment, scoped maintenance, and a notification in the app. Plugins add typed capabilities rather than arbitrary evaluation of user code.

Templates grounded in the current MeshMonitor setup include test/ping tapbacks, periodic/evidence-driven traceroutes, watched-node statistics, time sync, capability discovery, enrichment, and maintenance. They use the same engine as custom rules. Existing settings are examples; importing them does not silently enable transmissions or distance deletion.

The owner decided on December 24, 2026 that M4b has no time sync or maintenance template. Time synchronization, key maintenance, and other remote administration stay unsupported until an authorized administration path exists. The M4b brief records the decision.

Persist schedule cursors, run identity, action attempts, cooldown keys, and responder selection. Follow the [runtime schedule contract](../architecture/runtime-and-operations.md#health-logs-metrics-and-time) for IANA timezone handling and skipped-offline startup recovery so restarts never trigger a burst of catch-up transmissions. Live-message rules evaluate logical input once, while reception-level rules are explicitly different. Apply freshness policy to retained MQTT/import/replay events. Evaluate duplicate radio reports and multiple responding gateways without multiplying replies. Provide dry-run results, pause/resume, and reasons for every skipped or unsupported action.

## API and access defaults

Provide `/api/v1` HTTP routes, generated OpenAPI, generated TypeScript client types, and schema-validated live events. Keep documented command outcomes, filters, pagination, error shapes, plugin capabilities, and retention coverage. SSE is the initial browser stream; external clients can use authenticated HTTP streaming without browser-only assumptions.

Working account default: one bootstrap owner account, authenticated browser sessions, and scoped revocable API credentials. The [access model](../architecture/access-model.md) defines setup, recovery, permissions, transport, secrets, and message privacy. The network remains private LAN/Tailscale. Do not expose anonymous control or assume every broker-reported node is owned by the user. Additional users can use the same permission model without requiring SSO for the first release.

Working messaging default: channels and DMs through supported transports, honest delivery evidence, and required Meshtastic virtual-node compatibility with bounded cached replay under the [virtual-node contract](../architecture/virtual-node.md). Administrative operations require a verified capability and authorization. Preserve agreed client-facing names, ports, and required mobile behavior through contract/hardware tests before cutover. Internal listener ports, relay chains, bridge tools, and incidental presentation quirks are not preservation requirements. MeshCore virtual-node compatibility is not implied by MeshCore client/repeater collection.

Working migration default: begin with sanitized fixtures and fresh BunnyUI storage. No MeshMonitor importer is planned, because BunnyUI stands alone. Treat external enrichment and map tiles as optional providers with visible availability. The owner accepted online map tiles. The default is the OpenFreeMap dark style, with a built-in `No basemap` style when it is unavailable or turned off. Offline map packaging and public multi-user deployment are not first-release promises.

## Quality gates

Expose `format:check`, `lint`, `typecheck`, `test`, `test:integration`, `build`, `verify`, and `verify:browser` with real documented coverage once code exists. Apply Ruff formatting/linting and Pyright to Python, with pytest for unit and integration behavior. Check `.svelte` syntax, accessibility, and lifecycle with framework-aware tools, TypeScript, and real browser tests. Use Biome where support is stable; fill parser gaps explicitly.

Add contract generation/drift checks, migration/restore tests, API permission tests, dependency boundaries, deterministic replay, and runtime dependency audits. Pin package-manager/runtime versions, lockfiles, browser binaries, and image digests. Review package lifecycle scripts before allowing them. CI uses reviewed action pins and explicit permissions; publishing and hook activation remain separately authorized operations.

The [fixture and simulator plan](../architecture/runtime-and-operations.md#fixtures-simulators-and-failure-tests) names the sources of test data, the fakes, and the required failure cases. Initial benchmark fixtures should cover at least the present installation's scale, plus an explicitly synthetic growth/burst case. Measure visible nodes/links, event throughput, reconnects, query latency, frame behavior, worker lag, and indexed storage. Set numeric budgets from those measurements and an identified browser/host. Do not present unmeasured throughput targets as achieved performance.

### Milestone review and fix gate

The remaining milestones have these independent reviews. Keep completed milestones' review records with their acceptance evidence.

| Milestone | Required reviews | Evidence to inspect |
| --- | --- | --- |
| 6b. Scheduled summaries | Two. Qwen reviews privacy and correctness. Gemini reviews the interface. | Outbound message payloads, sharing controls, hostile and flooding inputs, deletion and retention of every copy, budgets, schedule recovery, and acceptance coverage. Review the request form, sharing review, and Summaries page using the compiled interface. |
| 6c. Phone access and push | One. Claude reviews access and push. | One allowed origin, proxy checks, rejected push addresses, device and key lifecycle, service worker scope, and device settings screenshots. |
| 7a. Unattended deployment | One. Claude reviews operating safety. | Backup, restore, key rotation, upgrade rollback, HTTPS exposure, process liveness, radio clocks, and deletion of one node's data. Review screenshots for interface changes. |
| 7b. Cutover | One. Claude reviews the handoff before the first real radio moves. | The rehearsed runbook for ownership, handoff and return, names, tailnet access, and first transmissions. |

Pin and verify the reviewer models used for each review. Follow the documented fallback when a required reviewer is unavailable. Use a fresh Claude review of the same screenshots where the approved Gemini fallback applies. Changes to required reviews or scope need maintainer approval.

1. Finish the implementation and its acceptance evidence, then freeze one sanitized, read-only snapshot for every review.
2. Collect the listed reviews from fresh sessions. The coordinator's assessment and failed or empty attempts do not count. Supply screenshots for interface changes.
3. Reproduce and consolidate findings in one ledger, and explain rejected claims.
4. Fix every confirmed high and medium defect, with regression coverage for behavior. Fix a low only when it is local to lines the milestone already changes, and list the rest in the milestone result.
5. Run the complete applicable verification on the integrated result. If fixes changed behavior, run one focused confirmation of the fix diff.
6. Record the reviews, dispositions, listed lows, and passing checks. Keep the milestone open while a listed review, a required fix, or an acceptance check is blocked.

## Delivery milestones and exit criteria

This is the only delivery sequence. Each row can be reviewed on its own. Real data arrives in milestone 3a through BunnyUI's own MQTT subscription, before any radio changes owner.

| Milestone | Reviewable result | Exit evidence |
| --- | --- | --- |
| 0. Compatibility spikes | Resolved dependencies; raw-frame access for Meshtastic against the 2.8 firmware simulator; one virtual-node client finishing its handshake against a fake radio; map and topology rendering samples; a simulated publication provider with two named endpoints; analysis tool and evidence contracts | Clean resolver and install results, recorded choices, protocol fixtures, a browser rendering sample, and a synthetic AI evaluation plan without production export. |
| 1. Foundation | Docker fixture deployment, migrations, health, owner setup and sign-in, scoped credentials, generated client, HTTP and SSE, module boundaries, a plugin manifest and loader with one first-party adapter, and an isolated UI component catalog | Reproducible checks, consistent snapshot/event resume, permission tests on every route, a plugin compatibility test, a migration/restore smoke test, and no hardware requirements. |
| 2. Unified visualization | Map with a configured basemap, node list and detail, inspector, topology, traffic timeline, link overlays, and statistics on replay data | Cross-source filters and time selection; no duplicate counts; no fabricated positions/links; responsive and keyboard checks; the scale fixture; recorded rendering and query budgets. |
| 3a. MQTT observation | BunnyUI's own MQTT subscription with channel decryption, remote-node enrollment, durable observations in partitioned storage, and source health on real data | Works with no radio attached and no other application involved. A test proves that the subscription never publishes. Decode coverage and storage growth are measured. Position override and coarse-versus-fine precedence are tested before live position data is admitted. |
| 3b. Direct Meshtastic ingestion | Serial, Bluetooth, and TCP sources, and Neighbor Info from radio and MQTT paths | Lifecycle, reconnect, and cache-replay tests; one scoped hardware handoff at a time, starting with a spare radio if there is one. |
| 3c. MeshCore ingestion | Companion, packet-logging repeater, and stock repeater adapters | Capability and lifecycle tests for each source type. |
| 3d. Retention | Partition maintenance, SQL workspace aggregates with bounded detail and catalog pages, rollups, disk limits, and data export; age pruning for receipts, committed work, logical packets, packet keys, source generations, source request keys, coverage, position checkpoints, cached receipt references, and quarantine; projected receipt payload compaction; preserve suppressed-cache receipt payloads and their partition prerequisites until their ordered anchors can be safely compacted, checkpoint baselines and referenced effective fixes, active idempotency windows, and permanent fixture keys | Drop, late-data, and disk-pressure tests; 90-day history-growth query and storage budgets; bounded same-packet lookup across retained partitions. |
| 4a. Manual commands | Identity review, trusted keys, and reversible node linking before transmission; supported diagnostics, traceroute results and history, and commands to MQTT-only nodes through a command radio, including the client proxy, or an explicit unsupported result | Unknown-outcome, pacing, and rate-limit tests; honest command evidence; forged unverified claims cannot cause or block authorized transmission; all command callers share one queue per radio. |
| 4b. Rules | General builder, templates, dry runs, run history, and airtime budgets | Duplicate, retained, cached, and forged-sender tests; schedule recovery without a burst. |
| 5a. Virtual nodes | Session server for the pinned Meshtastic apps | The [virtual-node acceptance list](../architecture/virtual-node.md#acceptance). |
| 5b. Messaging | Channel and direct conversations with delivery evidence; authorized redecoding of retained ciphertext after adding a matching key | Message privacy, redecoding provenance, and duplicate-delivery tests. |
| 5c. Tailscale publication | Provider selected within the [spike limits](../architecture/tailscale-integration.md#selection-limits) and named endpoints; separate least-privilege database roles for app, worker, and connectors | Two real named endpoints, accurate publication states, a rehearsed name migration, and database privilege tests. |
| 6. Mesh analysis and weather | Ask mesh Q&A, historical comparisons, independent weather context, and inactive rule drafts | Deterministic analytics/weather fixtures, authorization and budget enforcement, evidence/causality gates, task-specific model evaluation within authorized spend, and browser acceptance. |
| 6a. Simple interface | Four places in one panel over the map; guided setup that finds radios on USB, Bluetooth, and the local network; a dark and a light theme from one set of roles; alerts that are on from the start; expert views behind one Advanced section; and removal of the old interface | The screen check on every screen in both themes, a radio found and connected without typing its identity, a theme added in a test without a change to a component, a search that never opens a radio, every function of the old interface still reachable, and the five tasks tested with people. The close record has the evidence. The owner does the test alone |
| 6b. Scheduled summaries | Schedules from a form or a sentence; a `Summaries` page with a notice; mesh health summaries; and summaries of channels and direct messages, with a sharing switch for each channel and one for the direct messages of each network | Privacy, deletion, and retention tests over every copy of a message text; hostile and flooding message fixtures; schedule tests for downtime, clock changes, and restore; a separate monthly limit under parallel runs; a model evaluation with fictional messages within an authorized amount; and browser acceptance. The 6b brief holds the acceptance list. |
| 6c. Phone access and push | A supported HTTPS option through Tailscale Serve inside the owner's tailnet, an installable web app with its icons, and a phone push that says only that a summary is ready | One exact origin behind the proxy, refused push addresses, a push without private data, removal of devices with their session, tests against a fake push service, and one owner test on a real phone with fictional data. The 6c brief holds the acceptance list. |
| 7a. Unattended deployment | Operational runbook; a deployment profile with HTTPS, restart and process-liveness policies for each process, scheduled backups with a visible status, master-key rotation, and upgrade with rollback; a decided rule for the clock of connected radios; deletion of one node's positions and messages; audit log retention; and measured budgets for the complete installation | Restore, rotation, upgrade rollback, host reboot, and hung-process drills with simulated radios, against the documented targets of 24 hours of lost data and 2 hours to restore; a privacy test that searches every table after a node deletion; real-browser acceptance with one screen reader pass; and the full quality gates. No real radio is needed. Unattended use requires this gate. The 7a brief holds the acceptance list. |
| 7b. Cutover | BunnyUI collects from the owner's radios and broker and serves the existing names, one radio at a time, with a rehearsed return to the previous deployment | Every row of the hardware acceptance list in the 7b brief, passed or accepted as a limit by the owner: each radio and its recorded firmware handshake, each name, each required phone app, the first messages and rules, one radio returned and moved again, a period of unattended operation, and the owner's acceptance. Each handoff, name change, and first transmission needs the owner's authorization. |

The external feedback correction checkpoint precedes M3d work. It addresses current query safety, poison-work isolation, partition headroom, browser recovery, and the approved workspace composition without adding or reordering milestones. The fixture compose profile remains a development fixture, not an unattended deployment profile.

The order is 6, 6a, 6b, 6c, 7a, and 7b. The owner accepted milestone 6a on December 28, 2026, as its close record says. The owner decided on December 26, 2026, that the new interface is milestone 6a and comes before 6b. The owner decided on December 25, 2026, that scheduled summaries follow milestone 6 and come before cutover, and that phone push is its own milestone 6c. Milestone 7a reuses the HTTPS option of 6c and needs nothing else from 6b or 6c, so the owner can move it ahead of them. Milestone 7b starts only after 7a is accepted. Summaries run on time only while BunnyUI runs, so their daily use starts with 7a.

### Not in a remaining milestone

A design or a contract describes each of these, and no milestone builds it. The owner can assign any of them to a milestone. Until then, the interface reports each one as unsupported or does not offer it.

| Item | Described in | Reason |
| --- | --- | --- |
| Node management | [Node management plan and protocol inventories](node-management/README.md), [radio commands](../architecture/radio-commands.md) | The owner added this to the roadmap on December 29, 2026. The development checkout includes the passive fleet and a local Meshtastic name workflow verified with fictional fixtures and the upstream firmware simulator. Hardware qualification is pending. Other settings and protocols follow the staged plan. |
| Remote administration, time synchronization of other nodes, and key maintenance | [Radio commands](../architecture/radio-commands.md) | Owner decision of December 24, 2026: unsupported until an authorized administration path exists |
| Rules that read or answer direct messages | [Rules guide](../../backend/RULES.md) | Left out of 4b. Messaging has existed since 5b |
| The source coverage of each conversation in the list, and search in message text | [Messages](../design/features/messages.md) | Left out of 5b. The `Messages` panel beside the map was left out too, and has existed since 6a |
| Saved views, export as a job, and source comparison in Traffic | [Workflows](../design/system/workflows.md#settings-and-cross-cutting-states), [API requirements](../architecture/api-requirements.md) | Never assigned. Paged export exists |
| Answer feedback, saved reports, and export of analysis threads | [Mesh analysis](../architecture/mesh-analysis.md) | Not built in 6. Threads keep their answers for 90 days |
| Observed station weather, a National Weather Service adapter, and direct or local model adapters | [Mesh analysis](../architecture/mesh-analysis.md) | Not built in 6. The ports permit them |
| Virtual nodes for MeshCore | [Virtual-node contract](../architecture/virtual-node.md) | Not implied by MeshCore collection |
| Summaries by email or over the mesh | [Scheduled summaries](../design/features/scheduled-summaries.md#delivery) | Email sends the text to another service, and a mesh message uses shared airtime |
| MeshCore messages, requests, and repeater logins | [Radio commands](../architecture/radio-commands.md) | Owner decision of December 25, 2026: the first release observes MeshCore and does not transmit to it |
| The pages Networks, Activity, Integrations, and Display, and the link and node detail routes | [Workflows](../design/system/workflows.md#settings-and-cross-cutting-states) | Owner decision of December 25, 2026: they stay unbuilt in the first release. A new password needs the local recovery command |
| Plugins for adapters, rules, analytics, and UI panels | [Extension contract](../design/system/extensions.md) | Owner decision of December 25, 2026: source plugins only |

The [decision register](2026-12-22-project-plan.md#owner-decisions-still-needed) lists the items that still need an owner decision before they can go into this table or into a milestone.

BunnyUI stands alone at every milestone. It never reads from the current deployment, its virtual nodes, or its database. A radio belongs to one application at a time, so each hardware handoff takes that radio out of the current deployment until it is returned.

## Requirement coverage

Every confirmed requirement has a design home and a milestone. Update this table when a requirement changes.

| Requirement | Design | Milestone |
| --- | --- | --- |
| Unified map, topology, and filters | [Workflows](../design/system/workflows.md#map-and-topology), [components](../design/system/components.md#map-and-topology-at-scale) | 2 |
| Node data, positions, and telemetry | [Observation model](../architecture/unified-observation-model.md), [node detail](../design/system/workflows.md#nodes-and-node-detail) | 2, 3a, 3b |
| Traffic, statistics, and retention | [Runtime contract](../architecture/runtime-and-operations.md) | 2, 3d |
| Directional link evidence and Neighbor Info | [Observation model](../architecture/unified-observation-model.md#direct-link-evidence), [Neighbor Info](../architecture/neighbor-info.md) | 2, 3a, 3b |
| MQTT enrollment and decryption | [Observation model](../architecture/unified-observation-model.md#encryption-and-decode-state) | 3a |
| Serial, Bluetooth, and TCP sources | [Runtime contract](../architecture/runtime-and-operations.md#source-adapter-contract) | 3b |
| MeshCore clients and repeaters | [MeshCore sources](../architecture/unified-observation-model.md#meshcore-sources) | 3c |
| Identity review, trusted keys, and reversible node linking | [Observation identity](../architecture/unified-observation-model.md#networks-and-node-identity) | 4a, before any transmission |
| Remote commands | [Radio commands](../architecture/radio-commands.md) | 4a |
| LoRa-only remote access through a physical gateway and named client endpoint | [RF remote access](../architecture/radio-commands.md#lora-only-remote-nodes), [gateway client contract](../architecture/virtual-node.md#lora-only-remote-access) | 4a, 5a |
| Intermittent Bluetooth and Bluetooth-to-TCP gateway recovery | [Source adapter contract](../architecture/runtime-and-operations.md#source-adapter-contract), [client continuity](../architecture/virtual-node.md#intermittent-gateway-transport) | 3b, 5a |
| Traceroutes, discovery, responses, and rules | [Radio commands](../architecture/radio-commands.md), [workflows](../design/system/workflows.md#automation-rules) | 4a, 4b |
| Virtual nodes | [Virtual-node contract](../architecture/virtual-node.md) | 5a |
| Messaging | [Workflows](../design/system/workflows.md#messages) | 5b |
| Named Tailscale access | [Tailscale integration](../architecture/tailscale-integration.md) | 5c, and 7b for the existing names |
| AI analysis and weather | [Mesh analysis](../architecture/mesh-analysis.md) | 6 |
| Scheduled summaries | [Scheduled summaries](../design/features/scheduled-summaries.md) | 6b |
| Browser access over HTTPS, and phone push | [Access model](../architecture/access-model.md#transport), [scheduled summaries](../design/features/scheduled-summaries.md#delivery) | 6c, 7a |
| Deletion of message text, and of one node's positions and messages | [Access model](../architecture/access-model.md#messages-and-locations) | 5b, 6b, 7a |
| Complete API | [API requirements](../architecture/api-requirements.md), [access model](../architecture/access-model.md) | 1, then every milestone |
| Plugins | [Extension contract](../design/system/extensions.md) | 1, and 3a to 3c for source plugins. No milestone adds another kind, by owner decision of December 25, 2026 |
| Docker deployment and operations | [Runtime contract](../architecture/runtime-and-operations.md) | 1, 7a |
| Replacement of the running deployment, with a return path | [Tailscale integration](../architecture/tailscale-integration.md), [runtime contract](../architecture/runtime-and-operations.md) | 7b |

## Main risks

| Risk | Early signal | Response |
| --- | --- | --- |
| The Meshtastic library cannot supply raw frames, or lags firmware 2.8 | Milestone 0 spike | Use the pinned 2.8 definitions with BunnyUI stream framing |
| MQTT payloads cannot be decoded | Decode coverage in milestone 3a | Add channel keys, or show encrypted traffic honestly |
| Firmware 2.8 is still a prerelease line and can change | Contract tests against each new release in the simulator | Pin tested versions, and mark a radio on an untested version |
| Commands to MQTT-only nodes depend on gateways that the owner may not control | Requirements that stay unknown, or no replies in milestone 4a | Keep those nodes observation only, and state the reason |
| MeshCore sources provide little traffic | Milestone 3c capability test | Compare the companion and logging repeater, then place the better observer where it hears more |
| Storage grows faster than expected | Bytes per observation in milestone 3a | Adjust the disk limit and optional detail before cutover |
| Scope delays a usable replacement | 6b or 6c grows beyond its brief | Accept 6b without 6c, or move 7a ahead of them |
| A name or a place leaves with message text | Privacy fixtures of 6b | Sharing is off for every conversation at first, each message is filtered alone, and the exact payload can be previewed |
| The previous deployment takes a radio back | The nightly update of the host starts a stopped bridge | A handoff that survives the nightly job and a reboot, proven in 7b before the second radio moves |
| A connected radio has a wrong clock | Live traffic is counted as cached, and rules do not run | Decide the clock rule in 7a, and test a radio with a wrong clock |

## Immediate next step

Milestone 6b is in progress. Its scheduled summaries brief and the development handoff record the fixture-only worker checkpoint, the remaining API and interface work, and the evaluation with fictional messages.

Previous milestones retain their acceptance records in the handoff. New hardware windows, production-data model calls, deployment, and cutover each require their own scope.
