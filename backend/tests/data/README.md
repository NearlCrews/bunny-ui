# Foundation data acceptance

Unit tests require no services. PostgreSQL integration tests run only when
`BUNNY_UI_TEST_DATABASE_CONFIG` points to an explicitly marked, loopback-only
fixture connection file from the deployment test harness. The file references a
mode-0600 password file; no password or credential-bearing DSN belongs in a
command argument, test result, or fixture.

Each test creates and later drops a UUID-named schema inside that isolated
PostgreSQL database. Tests never connect to an existing application database,
radio, MeshMonitor, broker, or tailnet. The integration scenarios cover:

- Explicit migrations, an empty paused start, and durable submission before any
  visible projection change.
- Concurrent duplicate work submissions, idempotency conflicts, and gapless event
  commits.
- A failed multi-item projection transaction leaving both state and sequence
  unchanged before a successful retry.
- Exclusive projector ownership and fatal loss of its lock-owning connection.
- A real snapshot query paused after its cursor read while a concurrent
  projection commits, proving that state and cursor share one repeatable read.
- Resume cursors, permission filtering with cursor advancement, expired cursors,
  and restore epoch changes with transmissions paused.
- Schema mismatch refusing readiness and new work claims.
- An upgrade from revision `20261223_06` that dates each node name from its latest
  normal claim, without trusting replayed or cached claims.

The fixture adapter also has contract, lifecycle, unknown-plugin, incompatible
version, duplicate-registration, capability, permission, and configuration-schema
checks. Import-boundary enforcement and HTTP permission acceptance are integrated
by the composition root rather than duplicated in these tests.

Watch receipts use a 24-hour idempotency window measured from their creation,
scoped by the API to the actor's request key. Renewal takes a transaction advisory
lock for that key. A processed old work row keeps its ID, payload, creation time,
and processing time; only its deduplication key moves to `expired:<work-id>` so a
new submission can reuse the original request key. The rows remain available for
receipt history rather than being deleted. Pending work retains its request key
even after 24 hours, preventing a retry from duplicating a queued mutation. The
first-party fixture's initial deduplication key is permanent across restarts, so a
unit test keeps new optional link fields out of its stored payload.
