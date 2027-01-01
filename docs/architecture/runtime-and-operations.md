# Runtime, storage, and operations contract

Status: engineering defaults, December 23, 2026. These rules make the [architecture proposal](../plans/2026-12-23-architecture-and-delivery.md) buildable. The current implementation includes foundation access and projection, MQTT ingestion, and direct Meshtastic serial, Bluetooth, and TCP observation. Commands and rules are implemented under synthetic acceptance. Virtual nodes, publications, and mesh analysis are implemented, and their guides describe them. [Retention and summaries](../../backend/HISTORY.md) are implemented. Numbers without matching implementation evidence remain proposed defaults. See the foundation record, [MQTT contract](../../backend/MQTT.md), and [direct adapter contract](../../backend/DIRECT.md).

## Processes and the path between them

PostgreSQL is the only channel between the app, worker, and connectors. Each of them has its own [database account](access-model.md#database-accounts). The publisher has none. It speaks to the connectors over a private socket, and passes browsers to the app over another one. The optional finder has none either, and answers only the app over a private socket of its own. `NOTIFY` is a wakeup, and every consumer also polls, by default once per second.

| Role | Instances | Owns |
| --- | --- | --- |
| App | One or more | HTTP, event stream delivery, sessions, queries, source configuration, calculated facts, the runs of [analysis questions](../../backend/ANALYSIS.md), the [lookup of a town](../../backend/ANALYSIS.md#adding-a-place) for a weather place, and the [check for a new version](../user-guide/updates.md) |
| Projector (in worker) | Exactly one | Logical packet identity, projections, current state, and the event table |
| Scheduler and rules (in worker) | Exactly one | Schedule cursors, rule evaluation, rule runs, and automated commands. Runs between projection batches on the connection that holds the projector lock. See the [rules guide](../../backend/RULES.md) |
| Storage maintenance | Fenced worker, one bounded step between projection batches | Rollups, partition retirement, retention, and storage-pressure measurement, and the retention of analysis threads, spending records, weather, and radio settings |
| Connector supervisor | One local connector service currently | Starting, stopping, and fencing admitted direct and MQTT processes, plus saved MQTT checks |
| Source process | One per admitted source | The observation connection, safe local radio verification where applicable, bounded metadata collection, and source-scoped access to the shared private spool; the command queue of its radio, and the redacted snapshot for virtual nodes |
| Virtual-node session service (started by the connector supervisor) | One, only while a virtual node is on | Every app port and app session, including apps that connect through a name. See the [virtual node guide](../../backend/VIRTUAL_NODES.md) |
| Publication keeper (in the connectors) | One, fenced by a file lock | The stored Tailscale token, the calls to the Tailscale API, and the plan for the publisher, also for the [web name](../../backend/WEB_NAME.md). See the [publication guide](../../backend/PUBLICATIONS.md) |
| Model sender (in the connectors) | Two threads that send, and one that checks the key and ends lost requests | The provider key and the stored requests to a model. See the [analysis guide](../../backend/ANALYSIS.md) |
| Weather keeper (in the connectors) | One thread | The requests for weather |
| Radio check (in the connectors) | Two processes at most, started by the connector supervisor | Reading the name and the ID of one radio that a person picked, and pairing it over Bluetooth. See [adding a radio](../design/features/adding-a-radio.md) |
| Finder (optional, in its own container on the host network) | One | The names of the radios that are present, only when an administrator asks. It opens none and has no database access |
| Publisher (optional, a Go program in its own container) | One | One Tailscale device for each published name and for the [web page](../../backend/WEB_NAME.md), with its private key and certificate. No database access |

For [scheduled summaries](../design/features/scheduled-summaries.md) in milestone 6b, the app
claims due schedules with a row lock and prepares the permitted evidence. The model sender
in the connectors uses one separate send slot for summary requests. The storage worker
removes expired summaries by IDs and times with no access to their text.

Single-instance roles hold a PostgreSQL session advisory lock. A detected loss suspends owned work immediately and requires reacquisition through a fresh database session. Source admission additionally uses a five-second monotonic lease renewed only after a successful ownership-session query and commit. Children fail closed when that lease expires, including while the parent's database call is stalled. PostgreSQL connections use bounded establishment, statement, TCP-user, and keepalive settings; these are not a substitute for the application lease when an intermediary acknowledges TCP while withholding application bytes. The exceptions below allow passive MQTT spooling and inbound delivery to connected virtual-node apps.

## Source ownership and commands

Current collectors enforce generation, revision, restore-epoch, and exclusive file-lock ownership. Manual commands, rules, and virtual nodes use the command queue described below.

- The supervisor increments `source.generation` each time it starts a source process, and confirms that the previous process has exited first. Serial devices are opened exclusively.
- The source process is the only consumer of its command queue and the only place that enforces pacing. API requests, rules, and virtual-node client writes all pass through the same admission function and are recorded before dispatch.
- A claim uses `FOR UPDATE SKIP LOCKED` and stores the owner generation and a lease expiry. Every later state change is conditional on that generation, so a stale owner cannot update a command.
- Every command carries a deadline. An expired command is never dispatched.
- A command that was dispatched when its owner died becomes `outcome unknown` and is not requeued automatically.

A radio cannot enforce fencing. The exclusive process is what prevents two writers, so process exit must be proven before replacement, not assumed from a lease timeout.

For observation-only MQTT sources, loss of the supervisor database session suspends database admission, connection checks, new starts, and replacements. Existing source children may keep passive subscriptions and bounded local spooling while retaining their exclusive file locks. Recovery must reacquire the database owner lock before admission resumes; a competing owner stops the old children. This does not authorize transmissions or relax future radio ownership requirements.

When a direct source loses supervisor database ownership or its admission lease expires, it stops configuration requests and writes. A verified radio session already serving virtual-node apps may continue forwarding received packets while its parent is alive and its exclusive locks are held. Other direct sessions close. The supervisor starts a fresh session before writes can resume. A periodic pulse also interrupts a pending connect or write. Transport cleanup has a two-second cap before the supervisor's last-resort process termination. Already issued operating system I/O cannot be recalled atomically. Replacement requires the prior process to exit and its source, expected-radio, and applicable Bluetooth-address locks to become available. Duplicate enabled direct configurations cannot claim the same expected identity. Serial opens exclusively. Bluetooth rejects an already connected BlueZ device by default. Exact host-reserved, pre-paired addresses permit bounded recovery under the [explicit ownership policy](../../backend/DIRECT.md#device-access-and-ownership); source CRUD cannot grant that authority. Handing off a physical radio requires separate authorization.

## Source adapter contract

Each admitted direct or MQTT source runs in its own operating system process, isolating transport failures and preserving exclusive connection ownership. The current direct adapter uses bounded BunnyUI serial/TCP framing, a focused POSIX serial descriptor module, and Bleak for GATT, with one shared pinned 2.8 protobuf schema and metadata decoder. Serial setup avoids explicit modem-line changes and input flushing; per-device handoff acceptance also checks the reboot counter. It does not route protocol data through the older Meshtastic Python client's schema or callback thread. See the [protocol evidence](../research/2026-12-23-protocol-behavior.md) and [implemented adapter](../../backend/DIRECT.md).

- The supervisor owns reconnect with backoff, and treats a missing heartbeat from the source process as a failure.
- Blocking library calls run outside the event loop with a deadline.
- Raw inbound frames exist only at the bounded transport/session boundary. The current session generates safe local reads, and only normalized observations enter durable ingestion. A virtual node passes received packets to its apps without storing them as raw frames. See the [virtual node guide](../../backend/VIRTUAL_NODES.md).
- Bluetooth callbacks only wake the reader; they never perform database work or wait on a full queue.

Decode with protobuf code generated from the pinned 2.8 definitions, not with the definitions inside Meshtastic Python 2.7.11. That older release cannot read 2.8 signatures and reports a missing RSSI as 0 dBm. The shared implementation preserves explicit field presence instead.

The completed protocol spike selected BunnyUI stream framing. Direct serial/TCP frames are bounded to 512 payload bytes. Bluetooth reads and writes use whole characteristic values, serialize GATT access, and recover missed FromNum hints with 500 ms fallback polling. An empty Bluetooth queue is not EOF; an idle read timeout preserves a stream's partial frame. Operations and cleanup have deadlines, and the supervisor owns reconnect backoff.

A direct session verifies its explicit expected node identity, supported firmware metadata, and a fresh matching configuration completion. It repeats a local-only correlated configuration read 60 seconds after verification, with a default 90-second response deadline. TCP reachability, unsolicited traffic, queue responses, or Bluetooth notifications cannot replace that proof. This detects a gateway with a live TCP listener and an absent Bluetooth backend without treating a quiet mesh as dead. Health exposes the last radio verification and failure detection times separately from transport duration and LoRa signal. These requests never construct an RF packet, administration message, configuration write, time update, or MQTT proxy request.

Configuration snapshots and unverified reception records remain `device_cache`, including replay after reconnect or spool recovery. They cannot refresh live traffic or signal evidence. Pinned firmware cache cases and live reception presence/time checks preserve the distinction after the handshake. Neighbor reports, direct RF receptions, and traceroute evidence retain separate direction and provenance. No raw frame, radio configuration, or secret-bearing cache is persisted.

## Current collector admission and device access

One connector service admits five active direct/MQTT collectors and two concurrent saved MQTT checks. Only one pending check may refer to a given MQTT row; direct sources have no independent competing check process. The [check of a new radio](../design/features/adding-a-radio.md#radio-check) is a separate process for a radio that no enabled source uses, and at most two of these run at once. Further enabled sources report `capacity_wait`. The service has a 1 GiB memory limit with swap disabled, one CPU, and 64 process slots. The [mixed fixture measurements](../implementation/2026-12-23-direct-source-resources.json) preserve three trials, including the final four-TCP-plus-MQTT run after snapshot suppression. The final trial used 647.83 MiB peak with seven simultaneous children, no swap or OOM events, and no collector generation change. All 18 receipts projected correctly: 14 counted receptions/logical packets and four excluded cache records. Each radio suppressed its unchanged periodic snapshot. These small synthetic trials do not establish physical Bluetooth, serial hardware, RF, Tailscale, maximum catalog, or sustained-throughput capacity.

Source creation through the settings page and its API defaults to disabled. The guided steps save a radio enabled, because the person has just confirmed which one it is. Synthetic profiles cannot enable configured sources. Serial access requires matching permissions and either a device mapping with an exact container-path allowlist, or the overlay for radios, which allows links under `/dev/serial/by-id` that lead to a USB serial port. Bluetooth access requires explicit runtime opt-in, host D-Bus access, and known disconnected BlueZ state. A collector never searches or pairs. Only the check of a radio that a person picked does, and only the finder searches for others. No device is taken over from another program. TCP uses an explicitly configured private LAN or Tailscale path. The separate [publisher](../../backend/PUBLICATIONS.md) gives virtual nodes their own names in Tailscale. It does not publish the web interface.

The fixture CLI selects the overlay for radios with `--radios`. The files for one fixed serial device and for Bluetooth are examples only, and the CLI does not select them. See the [deployment guide](../../deploy/README.md#device-access) before preparing a separately managed physical deployment.

## Ingestion when storage is slow or unavailable

Radios and brokers cannot be asked to wait, so overload behavior is explicit.

Current collectors implement bounded normalized-metadata queues, private spooling, and durable loss intervals. The spool holds no message text. While the database is away, a source process keeps the text of up to 500 messages in memory for up to 24 hours.

1. Each source process holds a bounded in-memory queue.
2. When the database is behind or unavailable, records go to a bounded on-disk spool in a private runtime directory, with mode-`0600` spool files excluded from backups. Default limits are 512 MiB in total and 24 hours of age. The spool never contains credential-bearing frames.
3. On recovery, the spool replays in order with the original receive times. Records are marked delayed, and rules treat them as historical. The storage rule and the deletion markers of [messages](access-model.md#messages-and-locations) are enforced during projection, so a replayed record cannot restore deleted text.
4. When the spool is full, optional records are dropped first: log lines, then telemetry, then duplicate receptions. A gap record states the source, interval, and dropped count.
5. Each source has a configurable ingress limit with a visible `Limited` state, so a broad MQTT topic filter cannot starve local radios.
6. New transmissions fail closed while an attempt cannot be recorded. This applies to the API, rules, and virtual-node clients. Cached replay and passive forwarding to virtual-node clients continue.

## Partitions, identity, and deduplication

PostgreSQL requires a unique key on a partitioned table to include the partition key. A packet heard on both sides of midnight would therefore become two packets if uniqueness lived on the history table.

- `received_at` is the UTC time at which a source process received the frame, taken from the host clock. History tables partition by `received_at` day. The 90-day period is measured from `received_at`. Database commit time is stored separately.
- A separate, unpartitioned `packet_key` table resolves logical identity across a rolling 24-hour window. Rows are keyed by `(network, key_version, digest, first_received_at)` and store the logical packet ID, its partition day, and a payload fingerprint. Retaining recent occurrences rather than overwriting a single mutable row per digest allows delayed 24-hour spool records to resolve against historical packets by their own `received_at` without clobbering newer live traffic.
- Meshtastic classification uses original host receive time, including delayed spool records. Milestone 3a recomputes the affected network/sender/packet-ID history in chronological order when a late record arrives. Occurrence windows remain anchored to their earliest matching reception; later repeats never slide the window. This replaces the undefined `max_skew` allowance. A 250,000-record identity budget fails explicitly with a recorded collection gap rather than returning partial counts. Milestone 3d must preserve these results when adding retention and incremental maintenance.
- Outside the deduplication window and within 24 hours, Meshtastic `(sender, packet_id)` matches follow the [protocol rules](unified-observation-model.md#logical-packet-identity): identical payload or ciphertext is marked `possible replay`, linked to the earlier packet, excluded from logical packet counts, and blocked from rule triggers, whereas a changed payload creates a new occurrence marked `packet_id_reused`. MeshCore content hashes outside their 2-minute window always create a new occurrence.
- Rows in `packet_key` become eligible for expiry 24 hours after the end of their occurrence window. Expiry and dependent-history maintenance belong to milestone 3d; milestone 3a does not discard identity evidence automatically.
- No foreign key points into or between partitioned history tables. Repositories own that integrity, and a test checks for orphans.
- Commands, rule runs, evidence bundles, and current state copy the facts they must keep. They never depend on a history row that can expire.
- There is no default partition, because it blocks concurrent detach. The worker creates partitions at least 7 days ahead, and health degrades when fewer than 2 days remain.
- A day is dropped only after every dependent rollup has recorded completion for it. Detach and drop handle one partition at a time, with a lock timeout and a retry.

## Rollup contract, version 1

After detail expires, only the rollup dimensions remain queryable. They are therefore fixed before live collection starts.

| Family | Dimensions | Measures |
| --- | --- | --- |
| Receptions | Network, protocol, source, connection, sender | Count |
| Signal | Network, source, receiver, heard node, evidence type, radio settings revision | Count, sum, minimum, maximum, and fixed-width SNR and RSSI bins |
| Logical packets | Four fixed scopes only: all sources, per network, per network and packet type, and per sender | Distinct packet count |
| Active nodes | Two fixed scopes only: all sources and per network | Distinct node count |
| Telemetry | Network, node, and metric | Count, sum, minimum, and maximum |
| Coverage | Source | Connected, limited, and gap intervals |

- Distinct counts cannot be added across sources, hours, or days, because one packet heard by two sources or across a bucket boundary is one packet overall. Each daily distinct count is computed from detail. Because logical packet identity is scoped to one network and one packet type (`encrypted` and `unknown` are explicit types), per-network and packet-type buckets within the same time bucket are disjoint and remain queryable for protocol and traffic-mix summaries.
- Keeping `network` and `source` on `Signal` preserves source-comparison, reception-quality distribution, and network-filtered link queries after raw detail expires, even if a source is later reassigned to a new network.
- The API rejects a filter that no family can answer for an expired range. It names the coverage limit and does not estimate.
- Buckets are hourly and daily in UTC by `received_at`. An hourly bucket is recomputed from detail while it is dirty and becomes final 48 hours after it closes. The 24-hour spool limit keeps late records inside that period.
- Retain hourly and daily buckets long-term. M3d measured both grains with the owned 90-day workload and preserves hourly rows for local-timezone day aggregation and exact boundary stitching across the raw-detail cutoff. This is a workload-specific storage decision, not a production capacity guarantee; the configured byte limit and pressure policy still apply.
- Live and delayed receptions count. Device cache snapshots, retained messages, and imports do not. See [ingest classes](unified-observation-model.md#ingest-classes).
- Each row stores the interpretation version and the immutable observation-time node IDs. Reversible identity links group member node IDs at query time rather than rewriting finalized rollup rows.

Rows exist only for active combinations. Measure their growth in milestone 3d before deciding whether hourly rows are kept without an age limit or are reduced to daily rows after a set period.

## Snapshot and event stream

- Only the projector writes projection tables and `ui_event`. It assigns a gapless sequence in the same transaction, so a client can never pass event 101 before event 100 commits.
- Other processes request a visible change by inserting a work item.
- A snapshot reads projections and the last sequence in one `REPEATABLE READ` transaction and returns `(epoch, sequence)`. Each SSE frame encodes `id` as `<epoch>:<sequence>` so standard `Last-Event-ID` reconnects carry both values without tokens in the URL. The stream sends every later event.
- Snapshot node, source, and link catalogs are bounded to 5,000 entries each, with exact totals and truncation flags. Links include only returned endpoints. Partial catalogs require explicit UI uncertainty; filtered workspace and paginated inventory APIs reach the remaining entries.
- The epoch changes after a restore or a projection rebuild. A cursor from another epoch, or one that has expired, receives a `resync` event, and the client requests a new snapshot.
- Events are kept for 1 hour or 100,000 rows by default. Updates are combined per object to at most 2 per second.
- Each event carries its permission scope and is filtered for each connection.
- A browser profile multiplexes one SSE stream across tabs through a `SharedWorker` (falling back to `BroadcastChannel` leader coordination or per-tab HTTPS/HTTP/2 streams where `SharedWorker` is unavailable). Without HTTP/2, a browser allows six connections per origin across all tabs, so separate map, command, and analysis streams would block ordinary requests. Signing out or expiring a session closes the shared stream and notifies every open tab at once.
- A proxy in front of the app must not buffer the stream and must allow idle periods longer than 30 seconds.

## Disk limits

The worker queries PostgreSQL for database and WAL sizes. It reads free space from a read-only mount of the empty capacity-probe subdirectory on the same filesystem. The operator sets a byte limit and a minimum free reserve. The default limit is 20 GiB.

| Usage | Action |
| --- | --- |
| 75% | Warn, and show projected days remaining |
| 85% | Stop storing raw log lines and raw frame bytes (marking affected intervals unavailable for retroactive channel-key decryption) |
| 92% | Release receipt payload copies when history holds them. Mark new duplicate and telemetry detail as temporary; reduce it in bounded steps only after late classification is settled and all dependent summaries are final. Preserve selector distinctions, current metadata, and exact summary counters. Pause weather history and new analysis bundles |
| 97%, or the free reserve is breached | Stop detail ingestion. Keep current state, commands, and audit records |

Deleting rows makes space reusable after vacuum; it does not directly return the relation's allocated space to the file system. Dropping eligible partitions returns their space. Every pressure transition is recorded. Limited detail has explicit coverage notes. At the stop threshold, new admission pauses without creating per-observation database rows; bounded local spooling and retry continue. Spool eviction or expiry records actual loss, while already admitted work that can no longer retain detail finishes with loss coverage.

## Configuration, upgrades, and rollback

- Environment variables and mounted secret files hold bootstrap values only: database connection, master key pair, independent retry and observation fingerprint keys, listen address,
  trusted proxy addresses, device mappings, and the directories that are shared with the publisher.
- Everything editable through the API lives in PostgreSQL with revisions. No setting has two writable homes.
- A one-shot `migrate` service runs Alembic under an advisory lock before the other services start. It then gives each database account its password and exactly the rights in the list, also on an existing installation.
- Each process checks the schema revision at startup and before claiming work. It stays not ready on a mismatch.
- An upgrade is stop, back up, migrate, and start. Rolling upgrades are not supported, and the resulting radio gap is recorded.
- Rollback restores the backup taken before the upgrade. Down migrations are not relied on.
- PostgreSQL minor versions follow the pinned image. A major upgrade is a documented dump and restore.

## Backup and restore

- Current installations use [manual backups](../../deploy/README.md#quick-installation). Milestone 7a calls for one backup per day outside the database volume, keeping seven. The recovery targets are at most 24 hours of lost data and two hours to restore.
- Scope: the database, private key material stored separately from the database backup
  (master private key, secret-retry fingerprint key, and observation fingerprint key
  with its key ID). The [state of the publisher](../../backend/PUBLICATIONS.md#state-of-the-publisher)
  is not included, because a second copy of a Tailscale device must never run. Existing unkeyed observation
  fingerprints in historical backups are not retroactively protected by an upgrade.
- A restored instance starts with transmission paused. It expires all queued and dispatched commands, advances schedule cursors without catching up, and changes the event epoch. Otherwise a restore could retransmit old messages.
- A restore sends no question again, because a request can have left after the backup. Every open question ends as `analysis_restored` at its full reservation, and previews are removed. The provider is turned off, because the restored records do not show what was spent since the backup. Compare the spending with the activity page of OpenRouter, and then turn the provider on again in Settings.
- In milestone 6b, restore also switches off summary schedules, ends open runs, and removes their unsent requests. A request that may have left keeps its reservation and cannot be sent again.
- The restore procedure is tested in milestone 1 and again in milestone 7.

## Health, logs, metrics, and time

- `/healthz` reports liveness only and needs no sign-in. `/readyz` checks the schema and database. The app Compose health check requests its loopback HTTP `/readyz` endpoint and
  requires a successful ready response with the configured Host. Connectors and
  worker check the runtime database schema. The worker also fails its health
  check if it has gone 90 seconds without completing a processing cycle. It logs
  transitions between degraded and recovered processing.
- Current source inventory reports state, normalized-record receive time, spool depth, drops, recorded loss, and reconnects. Workspace queries return collection coverage intervals. Direct inventory also reports verified radio identity, firmware, verification/failure times, and transport operation counters. The authenticated snapshot reports pending work, projection lag, quarantined work, and partition headroom. The header distinguishes processing problems from source failures. The storage API reports rollup backlog and disk-pressure state. The command history lists queued requests. No count of them is reported.
- Collection health is visible in the app header. A dead connector must not look like a quiet mesh.
- The threads for models, questions, and weather report a database that stays away: `degraded` after three failed attempts, and `recovered` once. The report names the thread, and no contents.
- Connectors share a 17-second join budget across helper threads after the source supervisor stops. Compose and the fixture allow 35 seconds for the whole role to shut down. An uncertain provider request counts in full.
- Logs are structured, size-rotated, and free of secrets, message bodies, and exact positions. A metrics export is optional.
- The host must synchronize its clock. Stored times are UTC. Cooldowns and pacing within a process use a monotonic clock.
- Fixed-interval schedules advance by elapsed UTC duration so daylight-saving transitions never double-send or stall. Wall-clock schedules (such as daily briefings or quiet windows) store an explicit IANA timezone, running once on fall-back days and at the transition on spring-forward days.
- When the scheduler starts after downtime, missed rules produce one `skipped_offline` entry for the missed interval. The cursor advances to the next future occurrence. In milestone 6b, a missed summary covers the missed period once, up to seven days, after ten minutes for sources to catch up. The summary schedule resumes at its next future occurrence.
- Times reported by nodes are untrusted. They never select a partition, order events, or authorize an action.
- A detected backward clock step pauses schedules and degrades health.

## Fixtures, simulators, and failure tests

Synthetic data written from the same assumptions as the decoder proves little. Fixtures therefore come from three places:

1. Authored scenarios with expected observations.
2. The pinned 2.8 firmware itself, built for Linux and run in its simulated radio mode. It produces real handshakes and frames without hardware or RF.
3. Later, sanitized recordings from BunnyUI's own sources, with the owner's go-ahead. A checked-in sanitizer rewrites node IDs, names, keys, coordinates, and text. A test fails if an unsanitized field remains.

No fixture comes from MeshMonitor, its virtual nodes, or its database.

A fixture is a timestamped stream of raw frames or MQTT messages for each source, plus its expected observations.

Current fixtures include owned pseudo terminals, injected GATT clients, loopback and containerized TCP radios, an isolated MQTT broker, real PostgreSQL, and controlled time. They cover a TCP listener that remains open after its radio backend fails, delayed or missing BLE notifications, cache replay, and source replacement. MeshCore companion/repeater fixtures and physical-device acceptance retain their later implementation boundaries. The [Meshtastic simulator](https://meshtastic.org/docs/software/meshtasticator/) remains a candidate for multi-node scenarios.

Required failure cases: database restart, disk-full response, source process killed during a command, broker redelivery and retained messages, a half-open TCP connection, a clock step, reconnection to a radio with a full cache, and records that arrive after their day has closed.

Milestone 2 owns the rendering budgets. M3d sets the following repeatable database budgets,
which later milestones must preserve. These are local synthetic acceptance limits, not
transport throughput guarantees or production service objectives.

| Workload | Limit |
| --- | --- |
| 300 nodes, 54,000 reports over a 90-day window spanning 91 UTC dates | Physical schema below 512 MiB, including retained receipts, recent receipt payloads, work, packet keys, history, read facts, computed summaries, and indexes |
| Hourly and daily summaries of that workload | Below 160 MiB; retain both grains without an age limit |
| Total physical bytes per observation in that workload | Below 10 KiB |
| Its default 24-hour workspace query | Below 5 seconds and 48 MiB peak Python allocations |
| Revision 08 upgrade of its full history | Below 64 MiB peak Python allocations |
| Actual admission of a 300-observation burst from 100 nodes | At least 20 successful observations per second |
| Admission and fenced projection of that burst, in batches of 100 | At most 30 seconds total and 30 seconds maximum monotonic submission-to-committed-batch lag; zero pending or quarantined work afterward |

The bulk storage fixture inserts mature retained metadata and computes summaries through
real maintenance. It excludes space left reusable by prior deletes and the cluster's WAL;
normal runtime storage policy measures database and WAL together. Python allocation peaks
exclude PostgreSQL and process RSS. The separate burst uses real admission and projection,
including role acquisition, partition creation, and receipt read-back. It admits the whole
burst before projection and does not estimate steady-state latency. Its source count,
active reporting hours, and absent telemetry limit any extrapolation of summary growth.
The M3d result owns measured evidence and
acceptance status.


## Foundation event clarification

The first EventSource request supplies the snapshot checkpoint through `after`; a reconnecting `Last-Event-ID` takes precedence. Neither carries a credential. OpenAPI publishes the event envelope and the `resync` and `session_expired` control schemas. A resync response carries no event ID and closes the stream. A new consistent snapshot establishes the next checkpoint. ID-only frames can advance over permission-filtered rows without exposing their kind or content. The API revalidates access while polling persisted rows, including quiet periods, and closes revoked or expired sessions.

Foundation restore runs with application, worker, and connector roles stopped. Under the projector lock, it revokes restored sessions and API credentials before assigning a new epoch and keeping transmissions paused. These are separate ordered transactions: a failure leaves a durable private restore-pending marker and keeps the roles stopped. Ordinary startup refuses that marker. Repeating the owned restore operation reapplies the archive, migrates it, revokes restored access, and rotates the epoch before clearing the marker. Startup and restore are serialized by a per-project operation lock. Queued and dispatched commands, open questions, and schedules follow the rules under [backup and restore](#backup-and-restore). Sealed secrets need the master key that the backup does not contain. The worker deletes audit entries after one year.
