# Mesh analysis and weather context

Status: AI-assisted current-mesh Q&A, weather context, and historical/pattern analysis are confirmed requirements, December 23, 2026. Milestone 6 implements slices 1 to 3 and the rule drafts of slice 4. The [analysis guide](../../backend/ANALYSIS.md) describes what exists, and [Built in milestone 6](#built-in-milestone-6) lists the differences. Saved briefings remain planned. See [research](../research/2026-12-23-ai-and-weather.md) and the [feature design](../design/features/mesh-analysis.md).

## Product scope and sequence

| Delivery slice | User questions and result |
| --- | --- |
| 1. Evidence-backed Q&A | What is visible now? Which directional links changed? What changed since yesterday? Return facts, coverage, charts, and evidence links. |
| 2. Historical investigation | Compare periods, summarize route/neighbor changes, identify recurring activity patterns, and inspect anomalies with reproducible calculations. |
| 3. Weather context | Compare site/grid weather with observed link and power history; explain plausible effects and competing explanations. Show observed versus forecast versus reanalysis distinctly. |
| 4. Saved briefings and drafts | Opt-in scheduled summaries and reviewed rule drafts that reuse the existing scheduler and rule builder. No independent AI radio scheduler. |

The first usable assistant is read-only. It can propose a filter, comparison, or draft rule. A draft enters the normal validation/preview/review flow and has no active side effects. It cannot silently send messages, trigger traceroutes, publish Tailscale endpoints, change radio settings, or enable rules. The user's question about existing data is not permission to collect new data over RF.

## Responsibility boundaries

```mermaid
flowchart LR
    UI[Ask mesh and saved investigations] --> API[Authenticated analysis API]
    API --> RUN[Bounded analysis runner]
    RUN --> TOOL[Authorized typed query tools]
    TOOL --> MESH[Mesh snapshots and deterministic analytics]
    TOOL --> WX[Weather service and cache]
    MESH --> E[Evidence bundle and fact IDs]
    WX --> E
    E --> MIN[Data minimization and policy]
    MIN --> P[Provider adapter]
    P --> MODEL[Configured model endpoint]
    MODEL --> CHECK[Schema, reference, and semantic validation]
    CHECK --> API
    API --> UI
```

Keep the analysis service, typed tool registry, analytics, weather enrichment, provider adapters, and presentation separate. Run jobs through existing durable work and API/SSE contracts. Do not block ingestion or the HTTP process on model latency. AI outages leave collection, statistics, weather tables, and the rest of the UI operational.

Begin with an OpenRouter adapter; the provider port permits direct Anthropic, direct OpenAI, and later local implementations. Do not implement all of them before evidence justifies the work. Normalize capabilities, structured output, tool calls, usage, cancellation, and error classes at that seam. Verify current request syntax in each selected SDK; an OpenAI-compatible endpoint is not a guarantee of complete feature equivalence.

Use existing PostgreSQL storage and aggregates. Add analysis runs, threads, evidence bundles, briefing schedules, weather products, and configuration records behind repositories. A dedicated vector store is unnecessary for the initial structured history. Optional documentation retrieval can be a later indexed source with citations and a concrete requirement.

## Bounded tool contract

The model receives only tools permitted for the authenticated caller and current feature. Every invocation is validated again by application code. Tools have typed schemas, finite result counts, bounded time ranges, a query deadline, and an evidence envelope. The model never supplies arbitrary SQL, file paths, shell commands, network URLs, or connector calls.

Initial read tools:

- `get_mesh_snapshot`: authorized nodes, sources, directional evidence summaries, health, and coverage at a defined cutoff.
- `get_link_history`: named endpoints, reporter/receiver, evidence type, metric, source, and bounded samples/aggregates.
- `compare_periods`: deterministic metrics, fixed cohorts, explicit denominators, sample counts, and coverage for two windows.
- `get_change_events`: route/neighbor events, verified configuration changes, source interruptions, node moves, and command outcomes where recorded.
- `get_activity_patterns`: deterministic time bins and labeled baseline/anomaly results with method/version and limitations.
- `get_weather_context`: permitted site/grid products, valid/issue times, quality, attribution, and location-match metadata.
- `get_evidence`: bounded detail for evidence already authorized and attached to the run.

Use existing domain service queries for these tools, not a second data-access path. The tools are also useful through documented analytics APIs without a model. Permission checks cover source/network access, message content, site location, history, and exports. Sharing a report or resuming a thread rechecks access to every attached object.

## Snapshot and evidence model

At submission, resolve `current` to an actual observation/ingestion cutoff and record freshness per source. A single cutoff is not proof that disconnected sources were current. Pin scope, time mode, network/protocol/source filters, selected object, requested comparison, and source revisions for that run. New arrivals do not silently change an answer in progress. Follow-ups use the pinned context unless the user chooses `Refresh context`.

Persist a bounded evidence bundle with run ID, caller scope, query parameters, analytics/method version, observation cutoff, source IDs, coverage/gaps, detail-versus-summary level, and immutable facts. A fact includes stable evidence ID, metric/unit/value, endpoints/direction if relevant, sample count/window, denominator where relevant, provenance, and derivation. Weather evidence additionally carries provider/product/model, spatial cell or station, valid interval, issue/run time, acquisition time, quality, and whether it is observed, forecast, or reanalysis.

Answers use a typed envelope: short summary, findings, related evidence IDs, hypotheses and alternatives, limitations, suggested non-executing next steps, chart/table specifications, and provider/usage metadata. Numerical labels and charts render from fact IDs and approved chart recipes, not model-generated HTML or executable code. Local evidence IDs are resolved by the server; the model cannot turn an invented URL into an accepted citation.

Validate schema, referenced IDs, scope, units, direction, known numerical claims, chart bounds, and prohibited action requests before completion. A bounded repair can address a malformed answer, within the same run budget. References and server-written values are exact. Checks of the wording recognize common phrases only, as the [analysis guide](../../backend/ANALYSIS.md#answers) lists. This does not prove all prose true; evaluate groundedness and causal language explicitly. Unsupported results stay incomplete or are rejected rather than being presented as verified.

Keep observed findings, computed associations, plausible hypotheses, and future forecast context separately labeled. Do not show an uncalibrated percentage confidence. Each answer identifies data that would distinguish competing explanations and says when the cause cannot be determined from the available observations.

## Analytics correctness

Deduplicate logical traffic while preserving reception counts. Compare the same receiver/reporter, protocol, radio configuration, evidence type, and source/cohort where possible. If any of those changed, segment the analysis and show the change rather than treating unlike measurements as one series.

Observed SNR is conditional on received/decoded packets. Missing packets cannot be assigned a low SNR, and absent observations do not by themselves establish packet loss or downtime. A delivery/success rate requires a known set of eligible attempts and an explicit response/acknowledgment policy; otherwise show reception/activity rates and their coverage. Neighbor-report cadence, source availability, MQTT retained/replayed data, and scheduler changes are confounders.

Start with transparent baselines: matched time windows, hourly/day-of-week bins, medians/quantiles, sample counts, and robust changes against an identified baseline. Only compute an uncertainty interval with a method appropriate to the data's temporal dependence; record the method and usable independent windows. Flag insufficient history and avoid pretending adjacent packets are independent experiments.

For weather associations, predefine the comparison, match compatible radio/source conditions, show wet/dry or relevant event counts and missing coverage, and check lag and seasonality. Correct for or explicitly limit exploratory multiple comparisons. A statistical association does not establish causation. Avoid learned outage forecasts until enough labeled history and held-out time-based evaluation exist. Reanalysis or later forecasts cannot leak into an as-of forecast evaluation.

## Weather enrichment

Implement a weather-provider port independently of the language model. Open-Meteo is the first forecast/reanalysis candidate; NWS is an additional US official-product adapter. An operator can disable weather or select sites without disabling mesh Q&A. Cache/batch by permitted grid/site and product, respect provider quotas, and retain attribution with derived reports.

Associate nodes with explicit fixed sites, verified position history, or operator-defined approximate areas. For a moving node, join the position valid at the observation time. No usable position means weather context is unavailable or site-level only. Do not assume the current coordinate explains historical samples. Path sampling is a separately labeled approximation, not an on-path sensor.

Keep credentials and exact locations local. A weather request inherently sends a location to its provider: expose that policy separately from AI export. Approximate-grid requests reduce precision but do not make a location anonymous. Send the LLM weather facts and coarse site aliases, not the location query or tailnet/device identity. More precise sharing is an explicit settings choice when needed.

Normalize stored temperature, pressure, wind, radiation, and precipitation to documented SI-based units at the adapter boundary. Preserve whether precipitation is a rate or an interval accumulation, its integration duration, and valid interval. Do not compare hourly accumulation directly to an instantaneous rate. UI conversions are explicit.

For the LoRa bands actually in use, consider RF propagation and installation/power mechanisms separately. A regional rain or wind forecast may motivate inspection of a susceptible installation, but it does not establish a measured link effect. A surface temperature/humidity value is insufficient to diagnose refractivity gradients. Known battery/charging and installation data can strengthen or rule out a hypothesis. No unconditional weather score is generated for every node.

Weather history needs its own retention and disk accounting, coverage, lag, and provider revision tracking. Preserve issue time, source payload/version or content hash where permitted, acquisition time, and normalized values. Never overwrite a previous forecast with a newer run. Reports must say when weather for a recent window is not yet available. Saved summaries can retain a minimal evidence bundle after raw observations expire, with permission-aware retention and a visible `Source detail expired` label.

## Privacy, trust, and resource limits

AI is disabled until a provider, credential, export policy, and budgets are configured. This planning task does not authorize paid tests or production data export. Default questions use metadata and aggregate facts, exclude message bodies, replace names with aliases, and omit native IDs, public keys, exact coordinates, tailnet names, and credentials from external prompts.

Aliases stay the same for a whole thread and are held locally. Aliases that changed on each run would change meaning in a follow-up question. One outbound filter applies the alias map to the question, the thread history, and every tool result, and the reverse map to the answer before display. A known name, node ID, or coordinate that cannot be mapped is removed, or the run stops with an explanation. Known names include short names and the earlier names of a node, which ingestion keeps for this purpose. The [analysis guide](../../backend/ANALYSIS.md#what-leaves-bunnyui) lists what the filter finds and what it cannot find. Aliases reduce direct identification. They do not make timing, signal, or weather series anonymous, and the disclosure says so.

`POST /api/v1/analysis/preview` returns the exact outbound payload for a question without sending it. The interface offers it before the first cloud run and on demand. The payload sent for each model turn is stored locally under the thread's permissions and retention, so the operator can check what left the system.

Mesh names, telemetry strings, message bodies, weather descriptions, and retrieved text are untrusted data. They cannot add tools, change system policy, or override permissions. Bound their lengths and treat instructions embedded in them as content. Do not enable hosted browsing, remote MCP, file uploads, code execution, or provider-side tools for the initial assistant. Render output as sanitized text and approved UI structures. Keep raw hidden reasoning out of application storage and logs.

Explicit export controls can later allow message-content analysis for an authorized question; it is not part of the default evidence bundle. An automatic rule must not expand data sharing. Local/private routing never falls back to a cloud provider without an explicit compatible policy.

Set per-run model-turn, tool-call, input/output-token, wall-time, concurrent-run, and monetary ceilings, plus daily/monthly account budgets. Reserve worst-case run cost transactionally before dispatch, including allowed retries and fallback models, then settle actual reported usage. Enforce reservations across scheduled and interactive jobs. Unknown pricing or usage must not be treated as free. A reservation with unknown usage settles at its reserved amount until it is reconciled by generation ID. Set a credit limit on the provider key as a second control.

Use fixed verified model/provider configurations and capability-compatible fallback allowlists. Do not relax retention or scope constraints to recover from an outage. Cancellation stops future tool/model work, but upstream billing may continue; UI copy must not promise a refund. Retry only classified transient failures with bounded backoff. A provider that cannot meet the configured policy remains unavailable.

Provider account retention must be verified separately from request storage flags. OpenRouter's current ZDR routing also depends on Safety Retention settings. The OpenRouter adapter always sends `provider.data_collection: "deny"` and `require_parameters: true`, sends `zdr: true` when the policy requires it, and shows whether the account permits Safety Retention. Direct-provider caching and optional features have their own handling. Display the effective policy and its last verification rather than an absolute privacy badge. See the [research findings](../research/2026-12-23-ai-and-weather.md).

## APIs, events, and persistence

Expose supported APIs for provider capabilities and write-only configuration, model profiles, connection checks, analysis submission/status/cancellation, authorized thread/history access, evidence retrieval, feedback, saved reports, briefing schedules, usage/budgets, weather sites/products/cache status, and draft creation. Reading analysis, using cloud inference, viewing message content, administering provider settings, and activating a rule map to separate [permissions](access-model.md#permissions).

Use the existing durable jobs and resumable SSE contract for queued, collecting evidence, waiting for weather, analyzing, validating, completed, partial, canceled, failed, and budget-blocked events. Stream stage progress immediately. Publish answer blocks only when their references and structure have been validated; do not present half-formed prose as a completed conclusion.

Record model/provider as returned when available, configured profile revision, request/generation IDs, prompt/template/schema version, tool parameters, bounded evidence, token usage, cost/estimate, timing, cancellations, errors, and user feedback. Keep prompt text out of operational logs. It is stored only with its thread. Thread text and reports are application data, kept for 90 days by default, with export, deletion, and backup behavior separate from immutable operational usage totals. Deleting a thread removes its local content and caches under that policy; it does not imply upstream deletion beyond the provider's documented behavior.

Cache only authorized immutable evidence and validated outputs with scope, permissions revision, snapshot, tool/schema/model configuration, and export-policy version in the key. Never share a private answer between callers just because their question strings match. Recompute live context on refresh; mark old answers with their cutoff.

## Built in milestone 6

| Proposal above | Built | Reason |
| --- | --- | --- |
| Progress through the shared event stream | The interface reads the state of a run every 1.5 seconds | A run lasts seconds and has one reader. An event for each stage would need a permission scope for each person |
| Runs through the general job queue | Their own tables and states, and a thread in the app and in the connectors | The key may be opened only in the connectors, and the questions only in the app |
| Fallback models | None | A fallback changes who receives the data. A failed question can be asked again |
| A cache of validated outputs | None | An answer belongs to one person and one cutoff |
| Transport retries within the budget | One for each request, only after a refusal that cost nothing | A request that may have been processed is never sent twice |
| A bounded repair of a malformed answer | One for each question. It is a new request, and counts toward the 6 turns and the cost limit of the question | More repairs rarely help, and each one costs money |
| `analysis:use` alone for previews and threads | Also `observe:read` | Their facts and names describe the mesh |
| Export of threads | The authenticated JSON of a thread and its requests. No other format | It is complete, belongs to one caller, and needs no second permission rule |
| Command outcomes among the change events | Not built | The snapshot counts the requests that got a reply, and the history of a command stays with its node |
| Pattern hours in the time zone of the person | The answers use UTC. The analytics API accepts a time zone | A question does not say where the person is |
| Feedback and saved reports | Not built | Threads keep their answers for 90 days |
| National Weather Service as a second weather provider | Not built | The port permits it |
| A pinned view that no new arrival changes | Weather and weather sites count from the time at which they were stored. A mesh record counts by its reception time, so a late record can still enter an earlier view | A stored copy of all mesh records for each question would need a new storage design. The result says when later records can change it |
| Comparisons separated by the complete radio configuration | By the radio, its preset, and a local key of all LoRa settings that change a link, for direct Meshtastic sources | Other sources do not report settings, and a result says so. Records without a key are never compared |

## Evaluation and release gates

Use synthetic fixtures and expected facts before any live inference evaluation. Then run a deliberately bounded paid evaluation only after an owner-configured credential, data policy, and spend authorization exist.

Include these cases in a repeatable task suite: duplicate MQTT/RF receptions; one-way neighbor evidence; genuine zero SNR; changed radio settings; source outage mistaken for mesh loss; differing receiver cohorts; inadequate transmission denominators; weather missing or reanalysis-only; historical forecast leakage; mobile node positions; injected instructions in node labels; unauthorized evidence; invented citation; a real node name typed into a question; a follow-up that refers to an aliased node; stale conversation permissions; budget exhaustion; incompatible fallback; cancellation; and proposed rule activation.

Measure factual/numeric agreement, correct direction and denominators, evidence reference validity, appropriate insufficiency/causal language, scope/permission compliance, prompt-injection resistance, tool/schema success, latency, token use, and total cost. All permission, side-effect, and evidence-integrity gate cases must pass. Investigate every unsupported factual claim before shipping; aggregate model preference alone is insufficient. Re-run this suite for model, provider, prompt, schema, or query-tool changes.

Use the same UI catalog, keyboard, responsive, reduced-motion, and browser gates as other features. Weather adapters get deterministic parsing, unit, time, lag, caching, and provenance tests. The milestone 6 record holds the results of the evaluation.
