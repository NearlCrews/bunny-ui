# Access, secrets, and privacy model

Status: private LAN and Tailscale access is confirmed. The rules below are engineering defaults, December 23, 2026, sized for one owner on a private network. Milestone 1 builds sign-in, so these rules come before the first route.

## Who is trusted

| Actor | Trust | Control |
| --- | --- | --- |
| Owner browser and API credentials | Authenticated | Sessions, scopes, and audit |
| Other LAN and tailnet hosts | Untrusted | Sign-in for the app, and the [virtual-node policy](virtual-node.md#access-policy) for port 4403 |
| Radio senders | Unverified claims. Anyone with a channel key can send as any node, and the default key is public | Authenticity class on each observation, and transmission budgets |
| MQTT publishers | Untrusted, including the gateway name | TLS verification by default, size limits, and retained-message marking |
| Plugins | Fully trusted code | Explicit installation only |
| Models and their providers | Untrusted output, and an external recipient of data | Read-only tools, validation, and export policy |
| Map tile and weather hosts | External recipients of viewed areas or site locations | Named in Settings, configurable, and optional |

Each observation records an authenticity class: `public-key verified`, `channel encrypted`, `plaintext`, `broker reported`, or `unverified`. Only the first is evidence of who sent it. A packet that a direct radio could not decrypt is `unverified`, because nothing about its contents was read.

Decoders limit frame size, repeated fields, and string length. A decoding failure is counted and does not stop the adapter. Node names and messages render as text, never as HTML or a map style expression. CSV export neutralizes formula prefixes.

## First run, sign-in, and recovery

- Until an owner account exists, only coarse `/healthz` and `/readyz`, setup status/submission, and static interface/catalog assets are public. Observation, access inventory, events, and OpenAPI require authentication. Setup needs a one-time token supplied in a private secret file; the foundation does not print it. There is no default password.
- Passwords are stored with Argon2id. Failed sign-ins are [limited](../../backend/AUTH.md#sign-in-limits) for each account from one address, so another host cannot lock the owner out, with a higher ceiling for each address and each account.
- Recovery is a [documented local command](../../backend/AUTH.md#offline-owner-recovery) run in a one-off container of the app service, while the app is stopped. It resets the owner password and revokes every session and every API credential. There is no network recovery route.
- Browser sessions are opaque and stored on the server. Cookies are `HttpOnly`, `SameSite=Strict`, and `Secure` over HTTPS. A session ends after 30 idle days or 90 days in total. The owner can list and revoke sessions. A revocation, a sign-out, and a recovery also end the open [analysis questions](../../backend/ANALYSIS.md#the-last-check-before-a-request-leaves) of that access. Quiet stream validity checks do not extend activity; ordinary authenticated requests do.
- The event stream uses the session cookie. A token never appears in a URL.
- A request that changes state must carry an allowed `Origin` and `Host`. When an `Authorization` header is present, session cookies are ignored completely (never falling back to cookie authentication), and requests authenticated with a valid API credential are exempt from the `Origin` check. Public setup and sign-in always require the allowed browser origin, even if an invalid Authorization header is supplied. There is one allowed origin for each [way into the app](#transport).
- API credentials are random 256-bit values with a recognizable prefix. They are shown once, stored as a hash, and sent only in the `Authorization` header. Each has a name, scopes, an optional expiry, a last-used time, and a revoke action. Only a browser session can create one. An API credential receives `403 browser_session_required`, so an expiring credential cannot extend its own access. Other administrative operations stay available to a credential with `admin`.

Tailnet identity is not used for sign-in in the first release. It can be added later as an identity source mapped to a local account.

## Permissions

| Permission | Allows |
| --- | --- |
| `observe:read` | Nodes, positions, links, traffic metadata, statistics, health, and publication status |
| `messages:read` | Message content, including in exports, live events, and analysis evidence |
| `messages:send` | Sending messages and canceling the caller's own waiting messages, both with `messages:read` |
| `radio:command` | Diagnostics and other transmissions |
| `rules:manage` | Editing, previewing, and activating rules. Activation also needs the permission for each action in the rule |
| `analysis:use` | Local analysis queries, previews, and the caller's own threads, all with `observe:read` |
| `analysis:cloud` | Sending evidence to an external model provider, with both permissions above |
| `admin` | Sources, networks, secrets (write only), publications, providers, credentials, retention, exports, and backups |

Every operation in the OpenAPI document declares its permission. A test fails on any route without one. The first release has one owner with every permission, and scopes limit API credentials. Additional users can use the same permissions later.

## Transport

- The supported browser path is HTTPS, through the [name of the web page](../../backend/WEB_NAME.md) in Tailscale, Tailscale Serve, or an existing reverse proxy. HTTPS also enables HTTP/2 for the [event stream](runtime-and-operations.md#snapshot-and-event-stream) and lets copy buttons use the clipboard.
- The Docker installation publishes the app on loopback. Plain HTTP is available for a loopback origin. Use [HTTPS through a trusted proxy](../../deploy/README.md#https-through-a-trusted-proxy) to reach it from another device.
- There are two ways into the app, and the app tells them apart by the socket that a request arrives on. Neither way accepts the host or origin of the other one.
  - The TCP port accepts only the configured public origin.
  - The private socket `web.sock` accepts only a name of a tailnet, `NAME.TAILNET.ts.net`, over HTTPS. Only the publisher can connect to it. The publisher ends the encryption, refuses every other name, and replaces forwarded addresses with the one that Tailscale reports. The socket is optional, and the TCP port works without it.
  - Port 4403 of the same name can lead to one radio. It has no password, so it accepts only devices of the [one Tailscale account](../../backend/WEB_NAME.md#the-port-for-the-meshtastic-app) that an administrator confirmed.
- The app rejects a request whose `Host` is not allowed, which blocks DNS rebinding.
  Forwarded headers are disabled by default. `BUNNY_UI_TRUSTED_PROXY_IPS` accepts
  a bounded explicit IP/CIDR allowlist for a configured proxy; wildcard trust and
  default routes are rejected. Successful sign-ins release their rate-limit
  reservation, and recovery clears previous login buckets. The supplied Compose
  file is a loopback fixture. An HTTPS proxy also needs an explicit public origin,
  as the [deployment guide](../../deploy/README.md#https-through-a-trusted-proxy) shows.
- Ports published by Docker bypass `ufw`, so a host firewall rule does not protect them. Bind each published port to a specific address.

## Secrets

| Secret | Stored | Protection | Rotation |
| --- | --- | --- | --- |
| Database passwords, one for each [account](#database-accounts), and master private key | Mounted secret files | Host file mode 0600, and never in the image or an environment listing | Documented procedure |
| Secret retry fingerprint key | App-only mounted secret file | Independent random 32-byte key, mode 0600. HMAC-SHA-256 binds submitted secret bytes to their kind and stable retry request context | Provision separately; rotation makes earlier secret-write retry keys conflict safely |
| Observation fingerprint key and key ID | Connectors-only mounted secret file and bootstrap key ID | Independent random 32-byte key, mode 0600; protects new decoded payload identities before queueing or spooling | Preserve separately; rotation requires a new key ID and creates an identity boundary |
| Broker, TCP source, and model credentials | Database | Sealed to the master public key, with a key ID. Write only in the API | Replace in Settings |
| Meshtastic and MeshCore channel keys | Database | Same | Replace in Settings > Networks |
| MeshCore repeater passwords | Database | Same | Replace in the source |
| Bluetooth pairing code | Database, for the minutes of one check | Sealed to the master public key. Write only in the API. The connectors remove it when they use it, and when the check ends or expires. Not part of a backup | Not applicable |
| Radio private keys | Not stored. They stay on the radio | Removed from frames before anything is written | Not applicable |
| Tailscale API access token | Database | Sealed to the master public key. Write only in the API. [Four calls](../../backend/PUBLICATIONS.md#the-stored-token) use it | Replace on the page `Phone app` before it expires, after at most 90 days |
| One-time Tailscale key | Not stored | Valid for one device and five minutes. It passes from the connectors to the publisher over a private socket | Not applicable |
| Tailscale state | The state directory of the publisher | Readable only by that service, and not part of a backup | Delete the device in Tailscale, then try the name again |
| Tailscale sign-in link for the [web page](../../backend/WEB_NAME.md) | Database, until the next report | Only for the browser session of an administrator. Not in a log or a backup. It adds BunnyUI to the network of whoever opens it | Ends after 30 minutes |

- The app holds only the master public key. It can seal a new secret (binding `(secret_kind, owner_type, owner_id)` as authenticated associated data so ciphertexts cannot be swapped across rows) but cannot read one back. Only the connectors hold the private key, and they open only the secrets they use.
- Separately, the app holds a random secret retry fingerprint key. Submitted credential objects are canonically encoded, and channel keys are normalized before a keyed HMAC covers their bytes and owning context. Persistence receives only that opaque digest for idempotency comparison. An exact retry succeeds; a changed secret with the same request key returns `409 idempotency_conflict`. No unkeyed password hash or reusable decryption capability is added. Secret writes fail closed when the fingerprint key is unavailable; source writes without secrets remain available.
- Provision `BUNNY_UI_SECRET_FINGERPRINT_KEY_FILE` as a private file containing base64 for exactly 32 independently generated random bytes. Do not derive it from the database password, setup token, or master key. Preserve it separately with the deployment's protected key material to retain retry compatibility. Rotating it requires new request keys for earlier secret writes; their old keys conflict safely without replacing saved secrets.
- Source `Validate` and integration `Check connection` requests preserve this boundary by running as short-lived validation work items claimed by the `connectors` or `worker` process, which also owns actual device and outbound network reachability. Two requests are exceptions, because an administrator waits for the answer. The app itself asks Open-Meteo for [a town](../../backend/ANALYSIS.md#adding-a-place), and GitHub for the public list of BunnyUI [versions](../user-guide/updates.md#what-bunnyui-asks-github). Each goes to one fixed address, needs no secret, follows no redirect, and has a limit for its time and size. The request to GitHub is the same for everyone, and an administrator can turn it off. Release notes are untrusted: the service turns them into plain text and checked `https` links, and the page shows them as text. Any unsaved candidate secret submitted for validation is sealed by `app` to the master public key for that ephemeral job and deleted as soon as the check completes.
- The independent observation fingerprint key protects newly collected decoded
  payload identities before queueing, spooling, or persistence. Historical unkeyed
  rows and spool entries remain readable and unchanged. Comparison across the
  upgrade or a key rotation is intentionally unavailable. See
  [collector key operations](../../backend/MQTT.md#evidence-and-privacy).
- A backup contains only ciphertext for these values. The master private key is backed up separately. A restore without it lists the credentials to enter again.
- A documented command re-encrypts stored secrets under a new master key.
- The app, the worker, and the connectors have no access to Tailscale state. The publisher has no database account, master key, or stored token. But it ends the encryption of the Tailscale address, so it [sees the passwords and sessions](../../backend/WEB_NAME.md#what-a-stolen-publisher-could-do) of people who use that address. The [finder](../design/features/adding-a-radio.md#finder) has no database account, key, or secret of any kind.
- The finder is on the network of the host, in a new installation too. A fault there could reach the home network, the internet, the services on 127.0.0.1 of this computer, and its abstract Unix sockets. It has no right to a device, and without Bluetooth its user ID is not the one of the person. `up --no-usb` removes it.
- With the finder, the connectors may open every USB serial port (`ttyACM` and `ttyUSB`), not only those of radios. BunnyUI opens only the one that a person picked or saved.
- The observation subscription uses its own broker account, limited to subscribing where the broker supports that. A [command radio](radio-commands.md#commands-to-nodes-reachable-only-through-mqtt) uses the account in its own settings.
- Raw frame storage excludes administration and configuration payloads.

## Database accounts

Run one BunnyUI installation per PostgreSQL cluster. Migrations use fixed cluster-wide role names and update their passwords. Separate database names in the same cluster would share those accounts.

| Account | Used by | Rights |
| --- | --- | --- |
| `bunnyui` | Migration, backup, and restore | Owns the schema. No running process holds its password |
| `bunnyui_app` | App | What the API needs. It can store a sealed secret, and cannot read one back |
| `bunnyui_worker` | Worker | Projection, rules, messages, retention, and commands. It removes old analysis threads by their IDs and times, and reads no question, request, evidence, or answer. No sessions, credentials, or sealed secrets |
| `bunnyui_connectors` | Connectors, source processes, and the session service | Sources, sealed secrets, admission, commands, decoding, and publications. The rounded weather sites, the filtered requests to a model, and its raw replies. They store the state, the reply, and the cost of a request, and cannot change its text or read a question as it was typed, the complete evidence, or the checked answer. No accounts, sessions, or API credentials |

`backend/src/bunnyui/storage/accounts.py` holds the whole list of tables and rights. The migration command applies it after each migration and after a restore, and removes every right that is not in the list. A table without an entry fails a test. The worker owns `observation_history` and its daily partitions, because PostgreSQL lets only the owner create and remove them. PostgreSQL has no narrower right for a new partition, so the worker could also create other tables, although no code does. It cannot change or remove the tables of another account. The app and the connectors cannot create any table. The integration tests run each process under its own account.

## Messages and locations

- Message bodies are stored apart from packet metadata and need `messages:read`. Without it, the API, events, exports, and evidence show metadata only.
- Bodies are stored by default for channels and for direct messages to or from the operator's own radios. An administrator can turn off saving for a channel or for the direct messages of a network. Other decodable traffic keeps metadata only.
- The installation keeps message text for 30 days by default. An administrator can change it to 1 to 90 days. The audit records the old and new durations. Expired text cannot be recovered by lengthening retention.
- The owner can delete the saved text of a message, a conversation, or all messages. Deletion also removes derived copies that reference that text. Aggregates keep counts only. Backups expire on their own schedule. A purge of one node's collected positions and messages is planned for [unattended deployment](../plans/2026-12-23-architecture-and-delivery.md#delivery-milestones-and-exit-criteria).
- Virtual-node replay limits messages by count and age. The publish review lists this, because any client that reaches the port receives them.
- Analysis threads are kept for 90 days after their last question. Only the caller who asked can read, [export](../../backend/ANALYSIS.md#api), or delete them.
- The [scheduled summary contract](../design/features/scheduled-summaries.md) treats conversation summaries, their outbound payloads, and their model replies as message text. Each copy expires by the oldest covered message's configured text retention deadline. A deletion of that message's text removes the copies and cancels any active run that used it. Run times, counts, and outcomes may remain for 90 days. Mesh health summaries have the analysis retention period of 90 days.
- A weather site is stored and sent only as a place rounded to 0.1 degrees. An external tile host learns which areas are viewed. Settings names both hosts and what each receives. The [analysis guide](../../backend/ANALYSIS.md#what-leaves-bunnyui) lists everything that leaves.

## Audit log

An append-only log records the actor, credential, action, target, result, and time for sign-ins, permission and credential changes, secret replacement, source and publication changes, identity links, rule activation, provider policy changes, exports, and deletions. Milestone 6b adds summary activation, sharing switches, and changes to the summary budget. These entries use opaque target IDs. The log holds no secret values, message bodies, conversation names, or model output from summaries. It is kept for 1 year.

## Plugins

A plugin runs with the full authority of its process, and a UI panel runs with the full authority of the session. The permissions in a manifest describe intent. They are checked at registration, but they do not contain hostile code.

## Acceptance

1. An unclaimed instance on the LAN cannot be claimed without the setup token.
2. A request from another origin, or with an unknown `Host`, cannot change state.
3. Revoking a credential closes its open event streams, and ends its open questions to a model.
4. A credential without `messages:read` receives no message text from any route, event, export, or analysis answer.
5. A database dump contains no usable credential or channel key.
