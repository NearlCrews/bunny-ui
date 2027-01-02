# MQTT observation

This module collects Meshtastic observations without attaching a radio. It has no command path and never publishes. Configuration and watched-node enrollment use the supported `/api/v1` API and the pages under `Connections`. [Direct serial, Bluetooth, and TCP sources](DIRECT.md) share its normalized ingestion, history, and workspace, while retaining separate transport and session responsibilities.

## Responsibilities

| Boundary | Responsibility |
| --- | --- |
| `domain/ingestion.py`, `domain/sources.py` | Normalized metadata, source settings, generations, and status contracts |
| `plugins/meshtastic`, `plugins/meshtastic_mqtt` | Shared pinned protocol definitions and metadata decoding, plus the MQTT envelope and subscription-only transport |
| `services/sources.py`, `ports/sources.py` | Source use cases and write-only secret sealing |
| `security/secrets.py` | Established HPKE library operations with context-bound ownership |
| `security/observation_fingerprints.py` | Keyed identities for decoded payloads, applied before an observation is queued, spooled, or admitted |
| `storage/sources.py`, `storage/source_runtime.py` | Revisioned configuration, process generations, and committed status/check work |
| `storage/ingestion.py`, `storage/ingest_tables.py` | Durable receipts, daily observation partitions, packet identity, and evidence reads |
| `storage/source_projection.py`, `storage/projector.py` | Visible state and gapless event checkpoints in the same transaction |
| `runtime/source_supervisor.py`, `runtime/observation_collector.py`, `runtime/mqtt_source.py`, `runtime/spool.py` | Shared process ownership, bounded metadata collection, MQTT reconnect, and durable local replay |

Plugins cannot import storage, application services, or experiments. The configured-source provider registers its public manifest without creating a fixture adapter. The composition root wires concrete implementations; API handlers receive services rather than database sessions.

## Supported API

Owner administration requires `admin`; observation reads require `observe:read`. Generated OpenAPI and TypeScript contracts specify exact bodies and responses.

| Route | Behavior |
| --- | --- |
| `GET /networks`, `POST /networks` | List logical identity namespaces or create one |
| `GET /mqtt/sources`, `POST /mqtt/sources`, `PUT /mqtt/sources/{id}` | Read administrative inventory, create a source, or replace a saved revision |
| `GET /networks/{id}/channels`, `PUT /networks/{id}/channels` | Show key presence or replace a write-only channel key |
| `POST /mqtt/sources/{id}/checks`, `GET /mqtt/checks/{id}` | Queue and observe a bounded saved-revision subscription check |
| `POST /mqtt/sources/{id}/nodes` | Queue watched-node enrollment using a native `!1234abcd` identity |
| `GET /nodes/{id}/data` | Read unverified identity claims and timestamped telemetry |
| `PUT /nodes/{id}/position-override`, `DELETE /nodes/{id}/position-override` | Queue an application display override or its removal |
| `GET /workspace`, `GET /snapshot`, `GET /events` | Query unified evidence and resume shared change events |

A saved topic includes everything below it, so `msh/US/MI` subscribes to `msh/US/MI/#`. A topic that ends with `#` stays as it is.

Routes above are relative to `/api/v1`. Mutations require UUID `Idempotency-Key` headers. Source and channel updates use saved revisions and return `409` on conflicts. Credential and key fields are write-only. A changed broker hostname, port, or TLS setting requires re-entering saved credentials. Connection checks verify a saved source revision; they do not prove RF connectivity, node ownership, or a command path.

Source, network, channel, enrollment, check, and position-override request keys
expire 24 hours after processing; pending work remains protected from duplicate
submission. An in-window replay returns its original receipt with `duplicate: true`.
A retry with the same request key must contain the same public settings and submitted secret. The application uses a separately provisioned private fingerprint key to compare credential and channel-key submissions without decrypting stored secrets. Changed values return `409 idempotency_conflict`; intentional replacement uses a new request key and the current saved revision. Preserve this fingerprint key across restarts. Rotating it makes existing secret-bearing retry keys conflict safely; use new request keys after rotation. It cannot open sealed credentials and is not stored in database backups.

Source creation defaults to disabled, and the interface always saves new sources disabled. Synthetic profiles reject live enablement. Use a separately initialized empty profile for configured collection. Disabling a source stops its process; configuration changes fence old admissions immediately and trigger a new process generation.

## Evidence and privacy

Every accepted delivery retains source, original host receive time, network, and origin generation. Daily partitions use host receive day. Logical traffic is distinct from deliveries. Retained records, map reports, cached records, and possible replays do not refresh live traffic counts. Spooling never promotes retained data into live traffic.

Gateway-reported signals, reported neighbors, and traceroute hops remain distinct. Unknown hops break a path. Duplicate copies of a neighbor report retain their delivery sources without multiplying link samples. An SNR of 0 counts as measured only when the same packet has an RSSI, because the schema does not say whether the SNR is there. It never proves a link.

Position selection preserves automatic history and override removals. A contained coarse cell may retain a finer earlier location without refreshing its age; movement outside that cell selects the new location. Retained positions only fill an otherwise unknown position, and untrusted or absent fix times keep freshness unknown. Quantized bounds are returned explicitly, so the renderer does not invent a metric uncertainty radius.

Decoded text is subject to the [message storage policy](MESSAGES.md). The observation spool, events, and logs exclude message text. The normalized packet record excludes administration and configuration bodies, private radio keys, and raw envelopes. Its ciphertext field can retain opaque unknown-key or other-node ciphertext. Names and public-key claims are unverified. A changed key claim does not silently replace an existing identity.

### Keyed payload identity

Deduplication and collision checks need a stable identity for each decoded payload. The protocol plugin computes an unkeyed SHA-256 digest that stays in collector memory. The shared collector replaces it with HMAC-SHA-256 before queueing the record, so new spool entries, receipts, history, and packet keys contain only the keyed value. MQTT and direct collectors use the same key, so equal payloads still match across transports and changed payloads still differ. Opaque ciphertext keeps its existing `ciphertext` identity.

The stored `fingerprint_kind` is `decoded_payload.hmac-sha256.v1:<key-id>`. The key ID is also part of the authenticated context. Payload fingerprints are compared only when their kinds are equal.

| Setting | Requirement |
| --- | --- |
| `BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_FILE` | Private file, with no group or other access, containing base64 for exactly 32 independently generated random bytes |
| `BUNNY_UI_OBSERVATION_FINGERPRINT_KEY_ID` | One to 64 lowercase letters, digits, periods, underscores, or hyphens, starting and ending with a letter or digit; defaults to `observation-v1` |

- **Access:** Mount the key only in the connector service. Do not reuse or derive it from the secret-retry fingerprint key, the master private key, or another credential. It cannot open sealed secrets.
- **Unavailable key:** There is no generated or public fallback. An invalid configured key stops connector startup. If no key file is configured, or it becomes unreadable later, each new source process reports `failed` with `observation_fingerprint_key_unavailable` before it opens the spool or connects. Saved connection checks store no observations and do not need the key.
- **Earlier records:** Rows and spool entries with the older `decoded_payload` kind remain readable and are not rewritten. A spool entry keeps its original identity on retry, so older digests can still reach PostgreSQL until those entries are admitted or expire. Existing unkeyed digests remain in the database and its backups until those records are removed.
- **Kind changes:** Different kinds do not match and do not cause false payload collisions. The tradeoff is that a replay or payload collision spanning the upgrade or a key rotation cannot be recognized from its payload. Packet ID, time window, port, and destination checks still apply.
- **Rotation:** Always assign a new key ID with a new key, then restart the connectors. Reusing an ID with different key bytes would make equal payloads appear to collide.
- **Backup and restore:** Include this key and its ID in the protected key inventory, stored separately from database dumps, which do not contain the key. Restore it as a private file with the same ID before starting connectors. If it is lost, provision a new key with a new ID; stored observations remain readable, but new payloads cannot be matched to earlier ones.
- **Existing profiles:** Initialization creates the key only for new profiles. Provision the file for an older profile before starting its updated connector service.

## Process and storage limits

One PostgreSQL session lock owns the local supervisor. If that session is lost, existing observation-only MQTT children may continue passive subscription and bounded local spooling, but database admission, checks, new starts, and replacements stay suspended until a new session reacquires ownership. A competing owner stops the old children. This exception never authorizes transmissions or radio control. A source file lock guards the entire connection lifetime, and known children must exit before replacement. Every ingestion admission rechecks source generation and configuration revision. A new generation can replay an older generation's spool while preserving its original network and receive time. Stable receipt identities make a database commit followed by a crash before spool acknowledgement safe to retry.

The supervisor admits at most five active collectors across MQTT and direct sources, plus two saved MQTT validation processes. Checks must refer to MQTT rows, with only one pending check per row; disabled saved MQTT rows can be checked without starting a collector. There is no independent direct-source check. The connector service has a 1 GiB memory limit with swap disabled, one CPU, and 64 process slots. Additional enabled sources report `capacity_wait`. The latest [mixed resource trial](../docs/implementation/2026-12-23-direct-source-resources.json) ran four synthetic TCP collectors, one MQTT collector, and two overlapping saved MQTT checks, with a 647.83 MiB connector peak, no swap or OOM, and unchanged collector generations. All 18 receipts projected, including 14 counted receptions and four cache records; each unchanged periodic radio snapshot was suppressed. The report preserves earlier trials. This small bounded trial is not a sustained-throughput or physical-device capacity claim. Earlier 512 MiB MQTT trials required swap or killed processes, so that provisional budget was replaced rather than treated as validated. Each receive queue holds at most 256 records, and source ingress is configurable. Reconnect and shutdown have bounded waits.

Direct sessions stop when supervisor database ownership is lost. Only existing subscription-only MQTT children can continue bounded passive spooling during that interruption. Direct configuration reads, RF transmission, commands, and virtual-node publication are not covered by this exception.

The shared private spool uses standard-library SQLite for atomic multi-process receipt admission and acknowledgement. Its default budget is 512 MiB of serialized normalized records with a 24-hour age limit. SQLite allocation, indexes, and its transaction journal require additional filesystem headroom. Priority eviction and expiry record dropped counts. If PostgreSQL and the local spool are simultaneously unavailable, loss receipts remain in bounded process memory; abrupt death can leave an unknown coverage gap rather than an exact count. The spool is not part of database backups. Its entries carry the database restore epoch; entries from an older epoch or an unknown origin generation are quarantined as counted losses so newer traffic can continue. A delayed entry whose receipt was already committed with different contents is removed and counted once as `receipt_conflict`, with its original source and receive time, and later entries continue. An identical retry is acknowledged without a loss. A conflict on a record's first admission still ends the session because it indicates a live identity defect. After receiving stops, one final capture pass covers the pending record and the full 256-record queue; each record is spooled or counted as lost. Loss receipts preserve their original interval and count, survive disabled sources and restarts, and are acknowledged locally only after projection commits. Recorded losses across connections come from committed gap receipts and projection failures; dropped-this-connection counters describe the current collector only. They are separate values, not an additive total. Lifetime loss counts do not keep healthy collection permanently limited. PostgreSQL detail expiry, rollups, disk pressure, and partition retirement remain milestone 3d.

Workspace reads fail explicitly above 250,000 records per bounded evidence slice. Late identity recomputation has a separate 250,000-record same-key budget; exhaustion records dropped evidence and coverage limits. The worker drains full batches immediately, retries lost database ownership with bounded backoff, and exposes pending work, oldest pending time, and projection lag in the snapshot API. UI events coalesce observation batches into one invalidation per projector transaction. Clients obtain packet detail through supported queries.

See the acceptance plan, [dependency references](../docs/research/2026-12-23-mqtt-implementation.md), and [plugin wire contract](../plugins/meshtastic_mqtt/README.md).
