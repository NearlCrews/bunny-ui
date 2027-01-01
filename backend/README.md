# Foundation backend

Run from the repository root using the locked environment and the [isolated Docker fixture](../deploy/README.md). The application never imports experiment packages and never reads the existing mesh deployment.

## Responsibilities

| Module | Owns | May depend on |
| --- | --- | --- |
| `domain` | Immutable observations, identity, cursors, access facts, and plugin contracts | Standard library and domain |
| `ports` | Typed persistence, observation submission, password, and adapter interfaces | Domain and ports |
| `services` | Authentication, observation use cases, and trusted plugin registration | Domain, ports, and services |
| `storage` | PostgreSQL transactions, repositories, migrations, and the fenced projector | Domain, ports, SQLAlchemy, Alembic, and Psycopg |
| `security` | Established Argon2 password hashing and context-bound HPKE secret storage | Public access/secret contracts, Argon2, and cryptography |
| `api` | HTTP validation, presentation, route permissions, and SSE delivery | Domain, services, FastAPI, Pydantic, Starlette, and AnyIO |
| `runtime` | Configuration, concrete composition, process roles, and shutdown | Concrete implementations |

`scripts/check_boundaries.py` enforces these imports and public plugin boundaries. Known-forbidden examples test the guard. Related code may share a module within its layer; a new layer, process, or package needs an actual responsibility.

API handlers never receive a database. Mutations enter durable work; only the lock-owning projector changes observation projections and the ordered event log. Snapshot state and its checkpoint share a repeatable-read transaction. Notifications are optional; polling persisted rows establishes correctness.

Authentication uses an injected password adapter and repository. Passwords use Argon2id; session and API values use random 256-bit tokens stored only as hashes. Access administration uses the service's permission checks and an atomic audit record. Recovery fences concurrent old-password session creation.

## Contracts and changes

`npm run contracts:generate` produces OpenAPI and a dependency-free native-fetch TypeScript SDK under `contracts/foundation-client/`. `npm run contracts:check` detects schema or generated output drift. Protected operations declare both authentication and `x-permission`; the explicit public operations declare `x-public`. Cookie and Bearer alternatives are documented, and an invalid Bearer header cannot fall back to a cookie.

Access lists use descending timestamp/identity keyset cursors. Audit queries require an explicit positive time range of at most 31 days. The initial observation snapshot is one bounded fixture response, not a paginated history query.

The event API starts with a snapshot cursor in `after`; reconnection prefers `Last-Event-ID`. Named events contain a versioned envelope. Permission-filtered rows can advance an ID-only frame. `resync` has no ID and closes the stream, requiring a new snapshot. Credentials are rechecked during polling, including quiet periods.

Add schema changes as explicit Alembic revisions and update the expected head. Tests use unique schemas in an explicitly supplied isolated PostgreSQL database. A failed migration rolls back the whole transaction; a downgrade uses a tested backup. See [migration details](migrations/README.md).

The [MQTT module](MQTT.md) adds source configuration, sealed write-only credentials, subscription-only ingestion, remote enrollment, partitioned observation history, position precedence, and source health. Synthetic and configured collection profiles remain separate. The [history module](HISTORY.md) supplies accepted retention and summaries. The [command module](COMMANDS.md) supplies manual diagnostics, and the [rules module](RULES.md) supplies automation.

The [direct source module](DIRECT.md) adds serial, Bluetooth, and TCP observation through one shared Meshtastic protocol package. Transport plugins own connections and framing; the protocol package owns session verification and metadata classification; the shared collector owns bounded buffering, durable replay, and status submission through public ports. Configuration, API presentation, and rendering remain separate. Source processes are the sole physical connection owners. The optional [manual command module](COMMANDS.md) dispatches through that existing owned connection.

The [MeshCore module](MESHCORE.md) adds full-public-key identities and distinct companion, packet-logging repeater, and stock status-only capabilities. Its provider uses the shared collector, source supervisor, ingestion port, queries, and observation histories. Protocol-specific projection is confined to `storage/meshcore_ingestion.py`; shared admission, metadata precedence, receipts, and replay stay in their existing modules. The additive observation format preserves the exact legacy Meshtastic encoding. Shared native radio access lives in `plugins/radio_io` without protocol parsing or database dependencies.

The [publication module](PUBLICATIONS.md) gives a virtual node a name in a Tailscale network, through a separate publisher program that holds no other secret. The [web name](WEB_NAME.md) does the same for the page of BunnyUI.

The [virtual node module](VIRTUAL_NODES.md) lets several Meshtastic apps share one direct radio through a TCP endpoint. It removes secrets, and sends app messages through the shared command queue.

The [analysis module](ANALYSIS.md) calculates facts about the mesh and its weather, and lets a model explain them within fixed limits of data and cost.

The [message module](MESSAGES.md) keeps conversations, sends messages from the web, and decodes stored packets after a channel key was added.

The [manual command module](COMMANDS.md) separates public identity decisions, query-time link groups, durable physical-radio queues, protocol encoding, evidence, source-owner dispatch, and optional firmware MQTT proxying. The service and API expose readiness and supported diagnostics while retaining explicit unsupported paths. Source revisions and generations fence dispatch, and uncertain outcomes are never automatically resent.
