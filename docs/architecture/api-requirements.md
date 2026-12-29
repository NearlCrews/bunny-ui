# API requirements

Status: confirmed coverage requirement, December 22, 2026. Contract rules updated December 23, 2026 as engineering defaults.

The owner requires an API for every application capability. Private LAN and Tailscale access is the deployment scope. Network location does not decide the account model or replace explicit API permissions. The [access model](access-model.md) defines sign-in, credentials, permissions, and secrets.

## Capability coverage

| Area | Required API surface |
| --- | --- |
| Networks and channels | Logical networks, source assignment, channel names, write-only channel keys, decode coverage, and the command radio. |
| Sources | Local and remote inventory, MQTT source setup, TCP endpoints, source capabilities, connection health, configuration, bounded validation jobs, and controlled lifecycle operations. |
| Nodes | Unified protocol/network-scoped identity, search, MQTT discovery/enrollment, explicitly watched remote identities, source observations, identity conflicts and links, position history with precision, telemetry, and metadata. Watching a node is the only user marking. A favorite flag read from a radio is a separate, labeled attribute. |
| Traffic | Packet/reception queries, logical traffic counts, filters, provenance, and retained history. |
| Links and topology | Meshtastic Neighbor Info reports, directional direct-link evidence, reporting-node identity, available SNR, route history, time windows, sample counts, and uncertainty. |
| Statistics | Traffic rates, reception quality distributions, source comparisons, and aggregate windows. |
| Mesh analysis | Authorized snapshot/query tools, analysis runs/status/cancellation, threads, validated evidence references, reports, feedback, model profiles, effective data policy, and usage/budgets. |
| Scheduled summaries | In [milestone 6b](../design/features/scheduled-summaries.md), schedule and history queries, revisioned writes, request interpretation, payload preview, channel and direct-message sharing, activation, deletion, scoped notices, and a separate monthly budget. Conversation text and names require message-read permission throughout. |
| Weather context | Provider capabilities/configuration, permitted sites/grids, forecast/observation/reanalysis products, valid/issue/acquisition times, historical joins, coverage, cache status, and attribution. |
| Commands | Supported diagnostics and controls, request identifiers, queue state, outcomes, and cancellation where possible. |
| Automation | Rule and schedule management, validation, dry runs, execution history, outcomes, and pause/resume. |
| Messaging | Supported channel/DM history, sending, delivery evidence, unread state, and deletion. |
| Virtual nodes | Configuration, capabilities, session/status reporting, and supported lifecycle operations. Meshtastic wire compatibility remains a separate interface. |
| Tailscale integration | Integration capabilities/configuration, named publication bindings, validation, desired/observed state, publish/drain/unpublish, verification evidence, and operation history. Separate inbound publication from outbound source routing. |
| Plugins | Inventory, compatibility, capabilities, configuration, health, and allowed lifecycle operations. |
| Access | Owner setup, sessions, API credentials and scopes, and the audit log. |
| Attention items | Current source, storage, and rule problems, plus items created by a rule's notify action, with acknowledgment. |
| Operations | Settings, storage/retention status, backup status, export jobs, and health reporting. |
| Presentation preferences | Saved filters, layer visibility, and supported workspace preferences. Local rendering and gestures do not require remote calls for every interaction. |

The coverage requirement does not imply that every future capability is in the first release. Each implemented capability must have an API when delivered. Unsupported protocol operations must be discoverable and report a clear unsupported result.

## Proposed contract rules

- Provide a versioned HTTP API described with OpenAPI, under `/api/v1`. Select the specification version after validating the chosen framework and client-generation tooling against current stable standards.
- Changes within `/api/v1` only add. Removing something or changing its meaning needs a new version.
- Deliver live events with SSE, using the envelope `{id, type, schema_version, occurred_at, data}` where `id` encodes `<epoch>:<sequence>` for standard `Last-Event-ID` resumption. Publish event schemas with the OpenAPI document. AsyncAPI is not required. The [event stream contract](runtime-and-operations.md#snapshot-and-event-stream) defines snapshots, cursors, and resynchronization.
- Return errors as `application/problem+json` (RFC 9457) with a stable `code`, a `request_id`, and field errors. Unsupported capability, permission denied, rate limited, and budget blocked have distinct codes. Return `404` when the target object itself is outside the caller's read visibility; return `403` (`permission_denied`) when the endpoint or visible object requires an action or content scope (such as `radio:command`, `messages:read`, or `admin`) that the caller lacks.
- Declare the required permission on every operation. A test fails on any route without one.
- Build the UI on these supported APIs and contracts. External clients must not need browser automation, database access, or private framework endpoints.
- Keep shared domain services authoritative for authorization, validation, and side effects regardless of caller.
- Represent source, protocol, observation time, server time, freshness, units, and evidence consistently. Use SI storage and explicit display conversion.
- Use opaque cursor pagination with a documented order, a default page size, and a maximum page size. History queries require a time range.
- Distinguish command acceptance, queueing, transmission, response, timeout, cancellation, and failure. Return a durable request identifier. Requests with side effects accept an `Idempotency-Key`, stored for 24 hours for each credential. Reusing a key with a different body returns 409.
- Limit requests for each credential, and return 429 with `Retry-After`. Transmission budgets are separate and also apply to the owner.
- Run exports as asynchronous jobs with the same filters and redaction as queries. An export expires after 24 hours. It requires `admin`, plus `messages:read` for message content.
- Record security-relevant changes in the [audit log](access-model.md#audit-log).
- Filter events by permission at delivery. Revoking a credential or session closes its streams.
- Allow clients to discover plugin and source capabilities. Plugin operations must participate in the same documented API and permission model.
- Support unified cross-source queries by default, with explicit network, protocol, source, connection, evidence-type, node, and time filters. Expose an observable node even when no source can control it.
- Return observation and command reachability separately. Broker connection, a gateway's last publication, fresh RF evidence, direct TCP reachability, and a confirmed command response are different facts.
- Keep secrets redacted in ordinary configuration/status responses. API completeness does not mean exposing credentials or bypassing permissions.
- Add executable contract tests for API schema conformance, permission behavior, external-client workflows, command retries, and live-event recovery.

The owner confirmed remote commands and 90 days of detailed observations, long-term summary statistics, and configurable disk limits. Expose command-path capabilities and outcomes, retention policy, actual retained coverage, storage pressure, and aggregate completeness through the API.

The milestone 1 foundation implements setup, sessions, credentials, a bounded access audit, one consistent fixture snapshot, watched-node metadata, resumable events, plugin inventory, and health. The generated [OpenAPI document](../../contracts/foundation-openapi.json) and [native-fetch SDK](../../contracts/foundation-client/index.ts) are executable contracts. Broader capability rows retain their delivery milestones.

Foundation access lists use descending timestamp/identity order and opaque `after` cursors, with `next_cursor` in each page. Sessions and credentials default to 50 items; audit defaults to 100; the maximum is 200. Audit requires `since` and exclusive `until`, with a positive range of at most 31 days. The initial observation snapshot is a single bounded fixture response.

Watching requires `admin`. Watch and credential creation require a UUID `Idempotency-Key`, namespaced to the authenticated session or API credential and the operation. Processed watch, source, network, channel, enrollment, check, and position-override receipt keys expire after 24 hours; pending work remains deduplicated until processing so a retry cannot duplicate a queued change. The first-party fixture initialization key is permanent across restarts. Credential replay returns the same metadata with `token: null`, because the plaintext token is not retained. Logout and deletion/revocation are naturally idempotent after their authenticated state change; retrying a revoked credential returns 401 rather than granting new authority.

Native Tailscale access is specified in the [integration design](tailscale-integration.md). Tailnet reachability does not replace application permissions, and compatible virtual-client commands must use the same source ownership and command arbitration as API calls.

The [mesh analysis architecture](mesh-analysis.md) defines read-only typed tools, reproducible evidence, permission-aware retention, and provider-independent answers. AI tool access uses the same domain services and authorization as ordinary clients. Provider administration, cloud data export, sensitive evidence, and rule activation are distinct capabilities. Model-generated citations, SQL, or action text do not become trusted API requests.
