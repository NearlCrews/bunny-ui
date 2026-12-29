# Authentication integration acceptance

These tests use the real `AuthService`, PostgreSQL repository, and maintained Argon2 password library. The shared database fixture requires a marked, loopback-only deployment config and isolates each test in a new migrated schema. It never contacts an existing deployment or reads production credentials.

Run against the [Docker fixture database](../../../deploy/README.md):

```sh
BUNNY_UI_TEST_DATABASE_CONFIG="$fixture_state/connection.json" \
  uv run --locked pytest backend/tests/auth
```

The suite covers:

- Incorrect setup tokens and simultaneous first-owner claims.
- Argon2id password storage and hashed opaque session/API credentials.
- Authorization-header precedence over a valid browser cookie.
- Idle, absolute, and credential expiration boundaries.
- Recovery, stale-password login fencing, individual revocation, and restore revocation.
- Limited scopes, rejected escalation, invalid scope sets, and invalid expiry.
- Concurrent idempotent issuance with one secret response, metadata-only replays, changed-body conflicts, and expiration of the idempotency record.
- Separate limits for an account from one address, an address, and an account, so that another host cannot lock the owner out, atomic concurrent request budgets, and generic denied-login errors.
- Exact failure counts across successful, concurrent, late, and refused sign-ins, and a lockout that local recovery ends.
- An atomic first claim that ignores exhausted sign-in limits and rolls back when its session fails.
- Forwarded client addresses accepted only from a configured proxy, without changing the Host or Origin policy.
- Action audits without raw passwords, setup tokens, session cookies, or API tokens, with each session or credential actor recorded as `kind:id`.

Initial verification on December 23, 2026: 30 tests passed against the isolated PostgreSQL 19 fixture. HTTP authorization, origin/host checks, stream revocation, and browser interaction have separate acceptance suites.
