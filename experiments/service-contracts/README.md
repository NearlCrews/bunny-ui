# Service contract experiments

These are isolated milestone 0 contracts, not a production API, authorization system, model runner, or Tailscale integration. All identities and endpoint names are fictional. No sockets, provider calls, radio requests, or database connections are opened by the publication fake.

`src/bunnyui_contract_spike/analysis.py` defines bounded read-tool requests, aware timestamps, pinned scope, directional facts, sample/attempt denominators, immutable evidence IDs, and locally validated answer references. Unknown fields and write-tool names are rejected. Seven read-tool names are enumerated; their query implementations and tool-specific arguments belong to the analysis milestone.

`publication.py` defines the provider boundary and an in-memory implementation for two named endpoints. Names use the reserved `.test` namespace and always report `simulated`, with remote verification false. The fake exercises identity authorization, name collisions, retries, revision conflicts, drain, rename, rollback, and unpublish. It does not prove persistent restart, concurrent database transactions, actual DNS, Tailscale policy, or mobile access.

`api.py` exposes only fixed fixture reads under `/api/v1/fixture`. It must not be deployed as the application API. Authentication, durable operations, and the production provider adapter follow the architecture milestones.

Run from the repository root:

```sh
uv run --locked pytest experiments/service-contracts/tests
npm run contracts:generate
npm run contracts:check
```

The generator exports FastAPI OpenAPI plus separate tool, evidence, and answer JSON Schemas into `contracts/`. The pinned Hey API generator produces TypeScript fixture API types. Drift checks regenerate into a temporary directory and compare contents; the compiler checks the generated types. Runtime schema validators, a typed request client, and production routes are foundation work.

Schema and reference validation cannot establish prose groundedness, authorization freshness, privacy filtering, or causal correctness. The [synthetic evaluation plan](evaluation-plan.md) defines those later gates. No cloud inference has occurred.
