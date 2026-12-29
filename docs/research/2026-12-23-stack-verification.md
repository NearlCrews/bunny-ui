# Stack verification

Checked December 23, 2026. These are observed current versions and a recommended architecture, not a resolved lockfile or tested installation.

## Recommendation

Use a Svelte/TypeScript browser application, Python/FastAPI backend and protocol workers, and PostgreSQL. This keeps both radio SDKs in their supported Python environment while using dedicated browser rendering libraries for the map and topology. The alternative all-TypeScript backend remains viable, but its headless serial/BLE and firmware parity would require more initial proof without a demonstrated product benefit.

Use Python 3.14 for the initial backend and connectors. Python 3.15 is released, but current Meshtastic package metadata explicitly requires Python below 3.15. Do not force an unsupported interpreter or add another backend runtime merely to change its version number. Refresh the exact 3.14 patch and Linux base-image digest during bootstrap.

Use the latest supported Node 26 LTS patch for frontend development/builds. Node is not required in the production backend container when it serves compiled static assets. Use TypeScript 6.0 for the whole frontend at first. svelte-check accepts 7.1, but typescript-eslint 8.77.0, which type-aware Svelte linting needs, accepts only versions below 6.1. Move to 7.1 when that range changes, rather than running two compilers.

The contract generator needs its own check. openapi-typescript 7.13.0 accepts only TypeScript 5. @hey-api/openapi-ts 0.99.0 accepts 6.0 and is the first candidate. Test its output in milestone 0.

## Authoritative version observations

| Area | Package/version | Metadata source |
| --- | --- | --- |
| UI | Svelte 5.63.0 | <https://registry.npmjs.org/svelte/latest> |
| Bundler | Vite 8.4.5 | <https://registry.npmjs.org/vite/latest> |
| Svelte integration | vite-plugin-svelte 7.4.0 | <https://registry.npmjs.org/@sveltejs/vite-plugin-svelte/latest> |
| Types | TypeScript 6.0.3 selected, 7.1.2 latest; svelte-check 4.8.2 | <https://registry.npmjs.org/typescript>, <https://registry.npmjs.org/svelte-check/latest> |
| Type-aware lint and contract generation | typescript-eslint 8.77.0; @hey-api/openapi-ts 0.99.0 | <https://registry.npmjs.org/typescript-eslint/latest>, <https://registry.npmjs.org/@hey-api/openapi-ts/latest> |
| Map | MapLibre GL JS 6.23.1 | <https://registry.npmjs.org/maplibre-gl/latest> |
| Topology | Sigma 4.1.4; Graphology 0.26.0 | <https://registry.npmjs.org/sigma/latest>, <https://registry.npmjs.org/graphology/latest> |
| UI quality | Biome 2.6.12; ESLint 10.17.0; eslint-plugin-svelte 3.24.1 | <https://registry.npmjs.org/@biomejs/biome/latest>, <https://registry.npmjs.org/eslint/latest>, <https://registry.npmjs.org/eslint-plugin-svelte/latest> |
| UI tests | Vitest 5.1.2; Playwright 1.66.1 | <https://registry.npmjs.org/vitest/latest>, <https://registry.npmjs.org/@playwright/test/latest> |
| API | FastAPI 0.168.4; Pydantic 2.14.4 | <https://pypi.org/pypi/fastapi/json>, <https://pypi.org/pypi/pydantic/json> |
| SQL layer | SQLAlchemy 2.1.10; Alembic 1.20.1; psycopg 3.3.10 | <https://pypi.org/pypi/sqlalchemy/json>, <https://pypi.org/pypi/alembic/json>, <https://pypi.org/pypi/psycopg/json> |
| Radio SDKs | Meshtastic 2.7.11; MeshCore 2.3.25 | <https://pypi.org/pypi/meshtastic/json>, <https://pypi.org/pypi/meshcore/json> |
| Meshtastic definitions | protobufs v2.8.3, compiled by BunnyUI. The library above predates 2.8 | <https://github.com/meshtastic/protobufs/tree/v2.8.3> |
| MQTT | aiomqtt 2.5.1 | <https://pypi.org/pypi/aiomqtt/json> |
| Rule text matching | google-re2 1.1.20261208, with Python 3.14 Linux wheels | <https://pypi.org/pypi/google-re2/json> |
| Password hashing | argon2-cffi 25.1.0 | <https://pypi.org/pypi/argon2-cffi/json> |
| Python tooling | uv 0.14.0; Ruff 0.17.8; Pyright 1.1.414; pytest 9.2.0; pip-audit 2.10.1 | Public PyPI JSON metadata for each named package. |
| Additional checker evaluated | ty 1.5.0 | <https://pypi.org/pypi/ty/json>, <https://docs.astral.sh/ty/reference/versioning/> |
| Database | PostgreSQL 19.0, supported current major | <https://www.postgresql.org/support/versioning/> |

The Svelte Vite plugin accepts Vite 8 and Svelte 5.46.4 or newer. Vitest accepts Vite 8 and Node 26. This is a metadata compatibility check; it does not replace a clean install, compiler checks, a built image, or browser tests.

Biome documents full Svelte support as experimental. Use Biome for its stable source surfaces, with framework-aware linting and a compatible formatter for `.svelte` files until a fixture proves broader coverage. Current ty is no longer the beta described in older local guidance; evaluate it fairly against SDK/Pydantic fixtures, while keeping Pyright as the initial documented checker unless parity justifies a switch.

## Design evidence

- [FastAPI modular applications](https://fastapi.tiangolo.com/tutorial/bigger-applications/) and [lifespan](https://fastapi.tiangolo.com/advanced/lifespan/) support explicit modules, startup/shutdown, and dependency overrides for tests.
- [FastAPI SSE](https://fastapi.tiangolo.com/tutorial/server-sent-events/) supports server-to-browser events with identifiers and reconnect semantics. Use HTTP for commands and SSE for live display changes; add WebSocket only if a concrete bidirectional streaming need emerges.
- [SQLAlchemy async usage](https://docs.sqlalchemy.org/en/20/orm/extensions/asyncio.html) requires a session per concurrent task. Keep transaction ownership explicit and sessions short.
- [PostgreSQL partitioning](https://www.postgresql.org/docs/current/ddl-partitioning.html) supports retention by time partitions. Dropping or detaching partitions has locking implications that require integration tests and operational scheduling.
- [PostgreSQL NOTIFY](https://www.postgresql.org/docs/current/sql-notify.html) provides wakeups after commit. Persist work/events in tables; a notification is not the durable message itself.
- [Svelte lifecycle](https://svelte.dev/docs/svelte/lifecycle-hooks), [MapLibre source APIs](https://maplibre.org/maplibre-gl-js/docs/API/classes/GeoJSONSource/), and [Sigma lifecycle](https://www.sigmajs.org/docs/advanced/lifecycle/) support a renderer boundary with stable IDs, incremental updates, and explicit teardown. Validate current APIs against pinned versions in the rendering spike.

Context7 was used for current FastAPI, PostgreSQL, SQLAlchemy, Svelte, MapLibre, and Sigma documentation. Registry metadata was fetched without installing dependencies or running lifecycle scripts.

## Current-installation sizing sample

A read-only snapshot of MeshMonitor at approximately 00:02 US/Eastern contained 5,901 source-scoped node records, 2,902 distinct native IDs, and exactly 10,000 retained packet-log records covering roughly 23.7 hours. The database file was 382,902,272 bytes. Average recorded packet payload was approximately 52.7 bytes.

This is a bounded, potentially capped historical sample, not the ingress rate of the future MQTT/MeshCore deployment. Database size includes other tables and indexes; packet payload size excludes record, provenance, index, and database overhead. Do not extrapolate 90-day storage from either value. Benchmark a replay corpus and measure the new schema before setting disk and throughput budgets.

## Bootstrap gates

Resolve dependencies in a disposable environment with lifecycle scripts disabled where supported. Check transitive constraints, Linux wheels, framework parser/type-checker compatibility, and actual container image availability. Then perform clean locked installs, API schema/client generation, protocol fixture tests, PostgreSQL migration/restore tests, and browser rendering checks. Record any justified version exception rather than silently downgrading or forcing an incompatible release.
