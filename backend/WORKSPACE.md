# Unified replay workspace

`GET /api/v1/workspace` requires `observe:read`. It exposes metadata and signal
observations, never message bodies. `/snapshot` and the durable watched-node API
remain supported. The generated OpenAPI and TypeScript contracts are canonical.

The query takes optional single-value `protocol`, `network`, `source`,
`connection`, `evidence`, `search`, `watched`, and `node` selectors. Search matches
node names and IDs literally, case-insensitively, including the ID that Meshtastic apps
show, such as `!0a1b2c3d`. Unknown query keys and duplicate
query values are rejected with 422. Protocol values are `meshtastic` and `meshcore`;
connection values are `serial`, `bluetooth`, `tcp`, and `mqtt`; evidence values are
the five stable `options.evidence_types` entries. Unsupported closed values receive
an `invalid_request` problem. Unknown source, network, or node identities receive
an `invalid_workspace_filter` problem with the selector field. Known selectors
that have no matching combination remain a successful empty result. `since` and `until` must appear
together as aware timestamps, with a positive interval of at most 31 days. The
interval is half-open, including `since` and excluding `until`.

The default fixture clock is December 23, 2026, at 12:00 UTC, with the preceding
24 hours selected. The response repeats that clock, default interval, chosen
interval, filters, and stable selector options. Every read uses one PostgreSQL
repeatable-read transaction, including its event cursor and watched state. The
cursor is a consistency checkpoint. Refresh starts again with the latest bounded
lists. It does not reconstruct a historical page from that cursor.

## Evidence and counting

Fixture packet identities are authored explicitly. Native packet IDs are metadata,
including zero, reused IDs, and IDs repeated on another network. They are never
used as the sole aggregation key. Multiple receptions share a logical identity.
Live and delayed receptions count; cache, retained MQTT, import, and possible-replay
records can be inspected but do not count or refresh last-heard. Their reception
classification preserves `device_cache`, `retained`, `import`, `possible_replay`,
or `local_report` rather than
RF evidence. A gateway's own transmitted packet uses `gateway_uplink`. These
labels do not extend the five RF evidence filter values. Source,
connection, evidence, and time selectors must match the same reception.

Counters and timeline totals cover all selected records before output bounds.
Logical packets enter the timeline once, at their first counting reception within
the selected range. Excluded observations have their own count. A source with
only retained observations can therefore show traffic rows while reporting zero
logical packets and zero counting receptions. Source association uses selected
observations rather than a node's original metadata source. Packet protocol and
network predicates apply to the logical packet as well. Evidence-only, source-only,
and connection-only filters each require nodes associated with matching evidence.

Each traffic row reports `reception_count` for counting receptions,
`observation_count` for all selected copies, and `excluded_observation_count` for
excluded copies. `received_at` and row ordering use the latest counting reception
when one exists, otherwise the latest excluded observation. Bounded detail lists
place counting receptions first, newest first within each class, so recent cached
copies cannot hide the counting evidence. Excluded-only rows stay explicitly
excluded. These counts describe the full selected group before the detail limit.

Neighbor reports preserve direction, reporting node, source, time, provenance,
and the reported neighbor's SNR. Carrier-reception SNR is separate evidence.
Repeated equal neighbor SNR reports can reflect a cached measurement.
`possibly_cached_repeats` exposes those repeats separately from independent samples;
a repeat does not add an independent signal sample.
A link's `sample_count` includes unknown signal values, while
`known_signal_samples` is the denominator for its mean `snr_db`. Zero is a known
value. There are no invented reciprocal or cross-protocol RF edges. A traceroute
hop is labeled evidence and is not a claim of a direct RF measurement. Aggregate
link IDs derive from the complete transmitter, receiver, reporter, source, and
evidence group key, with a versioned UUID5 identity namespace. Narrowing a window
can change samples and signal means without changing the link's identity.

Freshness is relative to the chosen `until`: two hours for node last-heard,
positions, and local reception evidence; twice the declared Neighbor Info interval
plus one hour for neighbor reports, with a 13-hour fallback; and
24 hours for traceroute evidence. Thresholds are returned for UI explanations, including each neighbor link's
`freshness_seconds` when available.
Last-heard uses counting receptions in the selected range. A missing timestamp
has unknown freshness. Positions are selected independently from traffic: use
the latest fix strictly before `until`, including a stale fix before `since`.
The unset coordinate pair `(0, 0)` is omitted; other zero coordinates are valid.
Future telemetry and future positions cannot replace a historical position.

## Cached records and power state

A radio repeats its saved nodes or contacts on every connection. History stores such a
record only when it differs from the one that the same source reported just before it, in
receive order, for that node and record type. An unchanged repeat keeps its complete
receipt, with the status `unchanged`. It adds no history row or position checkpoint, and
refreshes no age, name, or metric.

Records can arrive out of receive order. Suppose that a source reports A at minutes 0, 10,
and 20, and then delivers a different record B that it received at minute 5. B enters
history at minute 5. The first repeat of A after it then enters history at minute 10, from
its own receipt, with its original identity, times, metadata, and provenance. The repeat at
minute 20 is still unchanged and stays out. The fallback position is therefore B at minute
7, and A at minutes 11 and 21, as it is when the records arrive in order. None of these
records counts as traffic, and a live or map position still takes precedence over them.

`cached_receipt` makes this possible. It holds one row for each admitted cached record: its
cache key, receive time, tie-breaking ID, receipt ID, value digest, and whether history
holds it. It never copies a payload. A projection reads at most the nearest usable row on
each side, through the primary key. Records with equal receive times follow the order of
their position IDs, which is also how position selection breaks that tie.

The table has these limits:

- It tracks individual cached records. Both receipt tables are pruned according to the
  [history and retention policy](HISTORY.md).
- A row outside history depends on its receipt and on the daily partition of its receive
  time. If the receipt is missing, the projector ignores the row, never reconstructs the
  record, and restores the next repeat that still has a receipt. Until that repeat's time,
  the late change stays in effect. Retention deletes such rows with their
  receipts. If it removes history rows, it must also update the rows that refer to them.
- History keeps a record that a later arrival made redundant. For example, if A at minute 0
  arrives after A at minute 10, both stay.
- Revision 10 adds references for records that were admitted before the upgrade, but it
  does not change history. If an earlier build stored a late change without restoring the
  repeat after it, that interval stays wrong. The next cached record corrects the current
  value.

`cached_snapshot` is revision 09's table. The projector no longer uses it, and only a
downgrade writes it.

`battery_level` and `external_power` are alternative reports of one power state, so a node
shows at most one of them after its next accepted report. A report must be eligible to
replace the stored state under either name. A late report therefore cannot bring back the
other metric, and a cached report cannot replace a live one. A level of 100 percent or less
does not prove that external power is absent, so no report of its absence is created. Both
names share one key when cached records are compared, and the comparison includes the actual
name and value. A saved change from 55 percent to external power and back is three records.

## Bounds and coverage

Output bounds are 5,000 nodes, 10,000 links, 200 traffic rows, 20 receptions per
traffic row, 32 position-history samples per node, and 48 timeline buckets.
Bounds expose full totals and truncation. Necessary link endpoints can appear as
`context_only`; node and positioned-node statistics exclude that context. All
returned links reference returned transmitter, receiver, and reporter nodes.
Links that cannot fit those nodes are omitted and link truncation is explicit.
When a response is cut at 5,000 nodes or 10,000 links, the links with one of the person's
own radios at an end are admitted first, in key order, as long as they and their nodes
fit. An own radio is one with `own_source_id`. This also applies when a filter matches
only the other end of the link or its reporter. The matching nodes then fill the
remaining places in ID order, and the other links follow in key order. The lists keep
their order, and the totals still count everything. The page endpoints below are never
cut in this way.
Coverage intervals are clipped to the selected range and retain gaps and limited
sources. Missing observations never establish mesh-wide RF coverage.

An admitted observation that is quarantined, because its stored data cannot be
processed, appears as a `gap` interval with a `dropped_count` of 1. The interval lasts
one microsecond and starts at the original receive time, so exactly one of two adjacent
ranges includes it. It marks one lost record, not a disconnection. If history cannot
store that receive time, the interval starts when the work was queued. A quarantined
report from a known source appears as a `limited` interval with a `dropped_count` of 0.

M3d replaces the configured-source workspace reader with narrow metadata facts and
PostgreSQL aggregates. Counts and timelines cover the complete selected set before
node, traffic, or link previews are bounded. A statement timeout or range-edge
reconstruction limit returns `workspace_query_too_large`, never partial totals. The
legacy replay oracle retains its JSON limits for compatibility tests. Neighbor signal
folding streams narrow rows under its explicit sample budget.

`/api/v1/workspace/nodes`, `/traffic`, `/links`, and
`/traffic/{packet}/receptions` provide bounded keyset pages for the same filters.
`/api/v1/workspace/sources` and `/networks` traverse selector catalogs. Pages contain
at most 500 items, exact totals, the current event cursor, a continuation cursor, and
a change flag. Default time ranges freeze on the first page. A cursor belongs to its
route, filters, parent, interval, and database epoch. A restored database requires
restarting the traversal. Each request has its own repeatable-read snapshot.

A selected source or network remains in the compact options even when it falls
outside the first 200 catalog entries. Truncation is explicit, and the complete
catalog is available through its page endpoint. Configured position checkpoints
preserve the effective earlier fix without loading all earlier history.

A range that overlaps retired detail returns `detail_history_expired`; it is not an
empty complete result. Use the supported summary families for older intervals. See
[storage and history](HISTORY.md) for dimensions, completeness, policy, and exports.

Configured MQTT, direct Meshtastic, and MeshCore sources feed these same projections.
The fixture replay authors packet identities explicitly; configured ingestion applies
the separate deduplication rules documented in [MQTT.md](MQTT.md) and
[DIRECT.md](DIRECT.md). No inferred RF links are created.

## Notable packets

`GET /api/v1/workspace/movements` requires `observe:read` and supplies the packet view of
the map. It returns the notable packets of the last 15 minutes, newest first, at most 50.
`truncated` is true when more were notable. The browser asks only while the packet view is
on or a trace waits for its answer. The app reads the selected traceroute receipt IDs
from a database view. The raw logical packet table stays restricted to the worker.

A packet is notable when it is one of these:

- A message: who sent it, to whom, and when. Its text is never part of the response.
- A traceroute request, or the answer to one.
- The first packet of a radio that was never heard before, or not for six hours. The silence
  counts only if another radio of the same network was heard in its first half. Otherwise
  nobody may have listened. The own connected radios do not count.
- A request that BunnyUI sent for a person or a rule, and the answer to it. A request keeps
  the ID of its command, whether or not a radio heard it. Its answer names the command. A
  failed request or one routed over MQTT appears when a radio reported transmission, a peer
  heard it after dispatch, or a radio response shows an on-air attempt. A broker
  acknowledgment and a copy uplinked by the sending radio do not establish this.

Cached copies, possible replays, and authored fixture records are never notable by
themselves. The feed examines up to 100 dispatches in the time range and sets
`truncated` when more dispatches need examination.

Paths follow the rules for links above. A `hearings` entry names one radio that received the
packet over the air. `direct` is true only for the evidence that also supports a direct link.
A packet that does not name its sender has no link, but it can still be heard directly.
Otherwise `unknown_hops` counts the hops between, if the packet tells it, and names none of
them. A broker's copy of a packet that was passed on names no receiver. `internet_only` is
true when every reception came through the internet. `routes` lists the nodes of a traced
route in the order of travel. A null entry is a hop that did not name itself, and an
incomplete path ends before its destination.

Pass `cursor` back as `after` to read only what is new. Each read repeats the minute before
its cursor, because projection follows reception. A client therefore replaces a movement
with the same ID. The response holds names of nodes, but no positions.

## Processing health

`GET /api/v1/snapshot` requires `observe:read`. It reports processing health from the
same repeatable-read transaction as its event cursor:

- `pending_work`, `oldest_pending_at`, and `projection_lag_seconds` describe work that
  still waits.
- `quarantined_work` counts work that was set aside because its stored data can never be
  processed. The count is durable and covers every work kind. It is not limited to a time
  range, and no supported operation retries or clears an item.
- `partition_days_ahead` counts consecutive UTC days after today that have prepared
  storage. The worker prepares seven days. A value below 2 needs attention, and 0 can also
  mean that today is not prepared. A null or absent value means that it was not reported.

The node, source, and link catalogs each return at most 5,000 entries. Optional
`statistics.top_senders` names the three nodes with the most logical packets, counted over
every selected packet and not only over the page of the answer.

`bounds` describes the exact SQL totals, limits, and truncation flags. Every returned
link has its reporter, source, and target in the returned node catalog. Source
configuration and health reads cover only returned sources. A missing `bounds` field
in an older fixture retains its original complete-catalog meaning. Clients must show
a partial overview when a catalog is truncated, and use filtered workspace queries
or paginated inventory endpoints to reach entries outside the preview. Watch
confirmation accepts a newer authoritative workspace result as well as a snapshot;
it requires the same epoch and a strictly advancing event sequence.

The snapshot never includes the payload, kind, or reason of a quarantined item.
Anonymous `/healthz` reports only that the application is running.

Quarantined work also produces an ordinary sequenced event. An observation is part of
the batch's `source.observation` totals, and a report from a known source produces
`source.health`. Other work produces `projection.health` with a `status` of
`quarantined` and a `count` of 1. That count describes the event. The snapshot has the
total. A change in `partition_days_ahead` produces no event, so a client sees it in its
next snapshot.

## Event names

`GET /api/v1/events` uses the same event names for MQTT, direct Meshtastic, and MeshCore
sources. Earlier builds named seven of them after MQTT:

| Earlier name                 | Public name             |
| ---------------------------- | ----------------------- |
| `mqtt.observation`           | `source.observation`    |
| `mqtt.source.changed`        | `source.changed`        |
| `mqtt.source.health`         | `source.health`         |
| `mqtt.source.gap`            | `source.gap`            |
| `mqtt.node.enrolled`         | `node.enrolled`         |
| `mqtt.source.check.finished` | `source.check.finished` |
| `mqtt.source.check.expired`  | `source.check.expired`  |

`fixture.loaded`, `node.watched`, `node.position.overridden`, and `projection.health` did
not change. `schema_version` stays 1, because only names changed and no external client
depended on the earlier ones. A client that subscribes to an earlier name must use the
public name. The server never sends both.

An event that an earlier build stored is translated when it is read. Its cursor, epoch,
sequence, and data stay the same, so a client can resume from a cursor that it already
has. Durable work kinds and idempotency keys keep their `mqtt.*` values for every
protocol, because pending work and retries depend on them. The `/mqtt` configuration
routes apply only to MQTT sources and keep their paths.

## Installation and verification

Migration `20261223_03` adds distinct durable packet, reception, position, link
sample, and replay settings tables. The connector submits a versioned immutable
work item; only the projector writes visible replay and foundation projections
in the same transaction as `fixture.loaded`. The fixture version changed to `v2`
so a prior foundation installation can load replay once while preserving watched
metadata. Repeated connector starts do not create duplicate packets or samples.

`bunnyui_fixture.scale.scale_batch()` is an explicit test helper. It has no HTTP
file path or import selection. Its default fixture contains 5,000 nodes, 10,000
directional link samples, 6,000 logical packets, and 12,000 receptions. An actual
PostgreSQL run on this host measured a 0.908-second query and a 7,302,817-byte
uncompressed JSON representation. This is an initial measured baseline, not an
interactive latency guarantee. Browser rendering and transport costs require
separate measurements.

A cut response reads the links of the person's own radios separately. With 10,000 nodes,
about 20,000 links, and one own radio, that read measured 8 to 10 milliseconds for 4 own
links and 26 to 32 milliseconds for 2,000 on December 30, 2026. The complete query took
1.2 to 1.4 seconds with or without it. A response that is not cut does not run it.

No new dependencies were added. SQLAlchemy 2.1.10 remains pinned. Context7 was
consulted on December 23, 2026, for bulk inserts and transaction isolation; it
served the closest indexed 2.1.6 documentation. Primary references:
[bulk ORM inserts](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_6/doc/build/orm/queryguide/dml.rst)
and [connection isolation](https://github.com/sqlalchemy/sqlalchemy/blob/rel_2_1_6/doc/build/core/connections.rst).

The filter boundary uses FastAPI Literal query validation, checked through
Context7 on December 23, 2026; it served current documentation because the pinned
0.168.4 release was not indexed. The pinned runtime was verified by the HTTP tests.
Explicit query-key rejection and domain catalog
validation also protect direct service callers. Reference:
[FastAPI query parameter models](https://fastapi.tiangolo.com/tutorial/query-param-models/).

## Radio fleet

`GET /api/v1/fleet` requires `observe:read`. It includes observed and enrolled node
identities and verified local source identities before their first traffic. Use
`GET /api/v1/fleet/{id}` with the exact BunnyUI ID for an individual radio.
Both reads use stored evidence. They open no connection and enqueue no operation.

The default page contains up to 25 records. Supply `limit` (1 to 500) and
`page_cursor` for stable traversal ordered by ID. The response includes the
full matching total, next cursor, and a projection-change indicator. Search
matches literal text across the full inventory by radio name, native identity,
or BunnyUI ID. Optional selectors are `protocol`, `network`, and
`attachment=bound|other`. Bound means a configured direct session has verified
the identity in its current source generation. A disconnected source can still
have a bound identity. A source rename or reassignment cannot redirect a target.

A connection path reports its source, transport, effective connection state, and
last verified identity time. An observation path reports the source, transport,
MQTT relay flag, and latest retained sender-attributable reception through it.
The last-heard time excludes retained messages, cached contacts, and reports
about neighbors. Missing evidence leaves fields empty. For each source, the
fleet uses the timestamp of the firmware report to resolve an older claim.
The last connection heartbeat does not refresh that timestamp. Conflicting
versions with indeterminate ordering remain visible. Older session records can
have a null report time. The fleet omits session firmware from TCP endpoints
that could represent virtual radios. Administration uses the separate
[local radio name API](COMMANDS.md#local-radio-name).
