# Owner access and recovery

The [access model](../docs/architecture/access-model.md) defines who is trusted. This guide covers API credentials, local recovery, and request diagnostics.

## API credentials

Only a signed-in browser session can create an API credential. A request that authenticates with an API credential receives `403` with the code `browser_session_required`, even when that credential has the `admin` scope. An expiring credential therefore cannot create a permanent one.

A credential with the `admin` scope keeps every other supported administrative operation, including listing and revoking credentials and sessions. A credential without `admin` still receives `403 permission_denied`.

Creation requires an `Idempotency-Key`. The token appears only in the first response. A retry with the same key and fields returns the same credential with a null `token`, and changed fields return `409 idempotency_conflict`. The session must still be valid when the credential is stored, so a request that overlaps recovery cannot leave a new credential behind.

## Sign-in limits

Failed sign-ins count for 15 minutes. After one of these limits, sign-in answers `429 rate_limited` before it checks a password:

| Limit | Failed attempts |
| --- | ---: |
| One account from one address | 10 |
| One address, for all accounts | 30 |
| One account, from all addresses | 300 |

So another device that guesses wrong passwords uses up its own attempts, and the owner can still sign in from their own address. A refused attempt counts nowhere, and a successful one returns what it took. Two cases can still keep the owner out: a person with 30 or more addresses, and a proxy that `BUNNY_UI_TRUSTED_PROXY_IPS` does not name, because every device behind it then has the same address. Existing sessions keep working in both cases, and recovery clears the limits.

A browser that opens the page through its name on the tailnet counts with its own Tailscale address. It has a session of its own there, because a cookie belongs to one address of BunnyUI.

## Changing the password

`POST /api/v1/auth/password` takes the current and the new password, and needs a signed-in browser. An API credential receives `403 browser_session_required`. The new password has 12 to 256 characters.

A change signs out every other browser and closes their live streams. The browser that made it stays signed in. API credentials and [virtual nodes](VIRTUAL_NODES.md) keep working. A wrong current password answers `422 current_password_incorrect` and counts as a failed sign-in under the limits above. The audit records each attempt as `auth.password.change`, without a password.

## Live stream limits

One session or one API credential can hold 8 event streams open, and the app serves 64 at once. One more answers `429 too_many_streams` with a `Retry-After` of 30 seconds. A stream gives its place back when the client disconnects. The tabs of one browser share one stream when the browser supports shared workers.

## Offline owner recovery

Recovery runs on the Docker host and has no network route. It replaces the owner password and, in the same database transaction, revokes **all browser sessions and all API credentials**. It also clears the sign-in limits. It does not change saved sources, observations, or integration secrets.

Requirements: access to the Docker host, and the state directory of the installation. The command starts the database if it is stopped. It then stops the app, which closes network access during recovery, and asks for the password in a new container of the app service that publishes no port. The worker and the connectors cannot do this, because their database accounts have no rights on the owner.

Use this fixture command for the default loopback profile. For a separately managed HTTPS profile, use the same Compose project, overlays, and environment that normally start it. Stop its app, run `docker compose run --rm --no-deps app recover`, and restart the app with the same configuration after a successful recovery.

1. Run recovery from the repository root, and enter the new password twice at the prompts. Use 12 to 256 characters. The password is not displayed.

   ```sh
   uv run --locked python deploy/fixture.py --state "$fixture_state" recover
   ```

   Success prints this result, starts the app again, and exits with code zero:

   ```text
   Owner password replaced. All browser sessions and all API credentials were revoked. Sign in with the new password, then create new API credentials.
   ```

2. Sign in with the existing username and the new password. Create new API credentials, and update every client that used an old one.

The recovery transaction either replaces the password and revokes credentials together or rolls both changes back. The harness leaves the app stopped if it cannot confirm the result. Check that both passwords match, that the length is valid, and that the owner was already claimed. Then repeat recovery. This is safe even if the first transaction committed before the recovery command lost its result. If the harness confirms password replacement but reports a restart failure, use the fixture's usual `up` command, then sign in with the new password.

Never put a password in a command argument or an environment variable. For unattended use, write the password on two lines to the standard input of the command.

Restoring a backup, with `./deploy/compose.sh restore` or the fixture, is a separate operation. Its finalization step also revokes all sessions and API credentials, but it keeps the password from the backup.

## Request diagnostics

Every problem response contains a generated `request_id`. The app writes one matching JSON line to its container log:

```json
{"event": "request_failed", "level": "warning", "request_id": "00000000-0000-4000-8000-000000000000", "status": 403, "code": "browser_session_required"}
```

Client errors use the `warning` level, and server errors use `error`. The line contains only the request ID, status, and stable code. It never contains the URL, query, headers, body, username, address, credentials, or exception text. Successful requests are not logged.
