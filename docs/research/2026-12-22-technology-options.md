# Initial technology options

Researched December 22, 2026. These are candidates, not selected dependencies. Registry tags establish availability, not production suitability or compatibility.

## Primary findings

The official [Meshtastic Python API](https://python.meshtastic.org/) exposes serial, TCP, and BLE interfaces. Its [repository](https://github.com/meshtastic/python) documents event subscriptions and connection lifecycle behavior. That makes Python worth evaluating for a headless radio connector. Global pubsub callbacks and multiple connections require explicit attribution to the interface/source and lifecycle tests.

The [Meshtastic client API](https://meshtastic.org/docs/development/device/client-api/) describes the wire protocol across serial, TCP, and BLE. Virtual-node compatibility is its own protocol requirement; selecting an SDK does not automatically provide a complete multi-client proxy, cache, or replay implementation.

JavaScript packages are available, including `@meshtastic/core` and `@meshtastic/transport-node`. Package availability does not establish parity across Node TCP, serial, BLE, reconnect behavior, and current firmware. Inspect the official package source and reproduce the required headless flows before choosing an all-TypeScript service.

[MapLibre GL JS](https://maplibre.org/maplibre-gl-js/docs/) is a candidate for the geographic view. Its current source documents incremental GeoJSON updates using unique feature IDs. Evaluate clustering, layered evidence, selection, animation budgets, and mobile GPU behavior with realistic replay data.

[Sigma.js](https://www.sigmajs.org/) and [Graphology](https://graphology.github.io/) are candidates for topology rendering and graph data. Sigma uses GPU rendering. Validate edge direction, parallel observations, graph layout stability, accessibility, and shared selection with the map before adoption. A graph renderer must not determine the domain's link semantics.

[Svelte](https://svelte.dev/docs/svelte/overview) is a frontend candidate. Current documentation supports reusable reactive modules and typed context. Compare framework integration, design primitives, visualization lifecycle, and testing coverage before choosing it. Familiarity with another project is useful evidence, not a requirement to copy that project's stack.

[Docker host networking](https://docs.docker.com/engine/network/drivers/host/) is platform-specific. Containerizing the UI and services does not abstract away Bluetooth adapters, host D-Bus, or USB passthrough. Prefer an explicit hardware connector boundary with a documented Linux deployment and an option for remote collectors; supported platforms remain an owner decision.

## Current registry observations

Values below came directly from the npm registry, PyPI, and the official Node release index. Re-query before implementation. Framework plugins, compiler API consumers, native bindings, and target CPU images still need compatibility checks.

| Candidate | Observed version | Authoritative metadata |
| --- | --- | --- |
| Node.js latest LTS | 26.15.1, Lithium | <https://nodejs.org/dist/index.json> |
| Svelte | 5.63.0 | <https://registry.npmjs.org/svelte/latest> |
| Vite | 8.4.5 | <https://registry.npmjs.org/vite/latest> |
| TypeScript | 7.1.2 | <https://registry.npmjs.org/typescript/latest> |
| Biome | 2.6.12 | <https://registry.npmjs.org/@biomejs/biome/latest> |
| Vitest | 5.1.2 | <https://registry.npmjs.org/vitest/latest> |
| Playwright test | 1.66.1 | <https://registry.npmjs.org/@playwright/test/latest> |
| MapLibre GL JS | 6.23.1 | <https://registry.npmjs.org/maplibre-gl/latest> |
| Sigma | 4.1.4 | <https://registry.npmjs.org/sigma/latest> |
| Graphology | 0.26.0 | <https://registry.npmjs.org/graphology/latest> |
| Meshtastic JavaScript core | 2.6.7 | <https://registry.npmjs.org/@meshtastic/core/latest> |
| Meshtastic Node transport | 0.0.2 | <https://registry.npmjs.org/@meshtastic/transport-node/latest> |
| Meshtastic Python | 2.7.11 | <https://pypi.org/pypi/meshtastic/json> |

For example, the fetched Vitest metadata accepts Node 22.12, Node 24, or Node 26 and newer, and Vite 6.4, 7, or 8. This is only a partial compatibility check. In particular, do not repeat older TypeScript compiler API limitations without verifying the current 7.1 release and its consumers.

## Architecture candidates to compare

| Approach | Strength | Cost or unresolved evidence |
| --- | --- | --- |
| TypeScript UI and service, with TypeScript radio adapters | Shared language, types, contracts, and tooling | Prove Node serial/BLE/TCP support and lifecycle reliability with current upstream packages. |
| TypeScript UI/service with a Python radio connector | Official Python SDK offers all three required physical interfaces | An additional runtime and a versioned connector contract; validate attribution, backpressure, and failure recovery. |
| TypeScript UI with a Python service and connectors | Keep protocol handling, scheduling, and ingestion in one server language | Cross-language API generation and plugin contracts; benchmark live-event and analytics workloads. |

Rust is a possible later worker or connector choice if profiling or a specific integration justifies it. Performance assumptions alone do not justify adding a third implementation language.

Database selection is deferred until ingestion rate, retention, deployment hardware, query patterns, and concurrent users are known. Compare SQLite/WAL and PostgreSQL against those requirements. Avoid adding a time-series service or message broker before measuring a need.

## Tooling policy to implement after stack selection

- JavaScript/TypeScript: evaluate current Biome support, targeted framework linting, compiler checks, architecture rules, and report-only dead-code analysis. Verify parser coverage rather than assuming one tool checks every file type.
- Python, if selected: evaluate uv, Ruff, a current compatible type checker, pytest, and dependency auditing.
- Browser UI: real-browser interaction and rendering checks, accessibility checks, responsive coverage, and measured bundle/performance budgets.
- Docker: validate Compose configuration and image builds, then test supported CPU targets and restore procedures.
- CI: explicit permissions, reviewed action pins, workflow validation, and dependency update automation. Do not publish images or enable hooks during discovery.

Context7 was used to resolve and query the official Meshtastic Python, Svelte, and MapLibre repositories. Registry versions were fetched without installing packages or running package lifecycle scripts. No candidate stack has been built or benchmarked.

## Scope clarification: MQTT, MeshCore, and API coverage

The owner confirmed direct Meshtastic MQTT ingestion, a MeshCore layer, private LAN/Tailscale access, API coverage for all capabilities, and a map-first interface with topology available.

The official [Meshtastic MQTT integration documentation](https://meshtastic.org/docs/software/integrations/mqtt/) describes Protobuf ServiceEnvelope ingestion with gateway and channel identifiers, plus JSON formats for selected packet types. Keep broker/topic and gateway provenance separate from locally observed RF receptions. A broker observation does not by itself establish a direct RF link to the BunnyUI host. MQTT publishing, radio downlink, and forwarding policy remain explicit scope decisions rather than implied effects of subscribing.

**Superseded December 23, 2026:** firmware 2.8 removes MQTT JSON, so Protobuf is the primary format for observation and commands. See the [protocol evidence](2026-12-23-protocol-behavior.md) and [radio commands](../architecture/radio-commands.md).

The official [MeshCore Python library](https://github.com/meshcore-dev/meshcore_py) provides serial, TCP, and BLE transports for the companion protocol. The official [MeshCore CLI](https://github.com/meshcore-dev/meshcore-cli/blob/main/README.md) distinguishes its normal companion interface from direct serial repeater mode. the MeshCore repeater's repeater role therefore needs a separate acquisition/capability assessment. Do not treat a serial repeater connection as a companion packet stream or assume that collection requires a firmware or role change. The owner's intended MeshCore sources are still open.

The current [OpenAPI specification](https://spec.openapis.org/oas/latest.html) describes HTTP contracts, and [AsyncAPI](https://www.asyncapi.com/docs/tools/generator/asyncapi-document) describes message-based contracts. They are candidates for executable documentation and client tooling, not substitutes for implementation tests. Verify selected framework, schema-validator, and code-generator support before choosing specification versions. API coverage includes commands, automation, settings, and plugin capabilities as well as read-only mesh data.

The scope clarification used Context7 against the official MeshCore Python and Meshtastic documentation sources, plus the primary documents linked above. It made no live radio connections or configuration changes.
