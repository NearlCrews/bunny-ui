# Storage and history API

M3d passed owned synthetic acceptance. The milestone checkpoint records its acceptance status. APIs below use the normal installation authentication and error contracts. No endpoint selects a database path, arbitrary SQL, or an external download destination.

`GET /api/v1/storage/status` requires `observe:read`. It returns the policy, pressure decision, measured database and WAL bytes, free space when known, the retired-detail floor, maintenance progress, and a bounded growth estimate when samples support one. Unavailable measurements are nullable. A failed previously known database or WAL measurement preserves its prior restriction, and a last-known free-space reserve breach remains restrictive. A probe that has never been available does not prevent recovery supported by fresh measurements; the result remains unknown until every probe is known. Measurement age remains explicit when the policy changes. A retired-detail floor does not establish when collection started or prove uninterrupted historical coverage. The optional paired `summary_final_since` and `summary_final_until` identify a contiguous range of recorded final buckets, with every hourly and daily bucket present. This range describes completed computation, not uninterrupted collection or the absence of gaps and late changes.

`GET /api/v1/storage/policy` and `PATCH /api/v1/storage/policy` require `admin`. Changes include the current revision, positive integer `limit_bytes`, and nonnegative integer `minimum_free_bytes`. Mutations use the normal Origin check and UUID `Idempotency-Key`. Identical retries return their original result for 24 hours; a different body with that key conflicts. Revision conflicts leave the saved policy unchanged. Policy changes and exports are audited. Detail retention stays at 90 days; a byte limit never authorizes deleting younger detail early.

Storage thresholds include database and WAL usage. At 75%, report a warning. At 85%, restrict raw frames. At 92%, release redundant receipt payload copies once history holds them. Mark new duplicate and telemetry detail for bounded reduction after proven settlement and final daily summaries; retain full classification evidence until then. All receiver and selector distinctions remain separate, and source coverage explains the temporary and reduced phases. At 97%, or below the configured free-space reserve, pause new database admission without creating per-observation receipt or work rows. Exact retries of existing receipts still succeed. Collectors retain unadmitted observations in their bounded spool and retry after recovery; spool eviction or expiry records actual loss. Work admitted before the limit finishes with explicit storage-loss coverage. Existing current state, commands, and audit remain available. Missing probes are unknown, rather than zero. The worker can measure free space through an optional read-only database-volume mount configured with `BUNNY_UI_DATABASE_VOLUME_PATH`.

## Summary selections

`GET /api/v1/statistics/{family}` requires `observe:read`. Supply `grain=hourly|daily`, `since`, and exclusive `until` aligned to UTC bucket boundaries, with at most 2,400 buckets. Pages contain at most 500 records. A `page_cursor` preserves its selection and database epoch. The change flag detects observation events and maintenance changes to the selected bucket revisions. Each page is independently consistent; several HTTP requests do not share one database transaction.

| Family | Scope | Retained dimensions | Measures |
| --- | --- | --- | --- |
| `receptions` | None | Network, protocol, source, connection, and sender | Counted receptions |
| `signal` | None | Network, source, receiver, heard node, evidence, and settings revision | Samples, known counts, sums, minima, maxima, and fixed SNR/RSSI bins |
| `packets` | `all`, `network`, `network_type`, or `sender` | Only dimensions named by the fixed scope | Distinct logical packets |
| `active_nodes` | `all` or `network` | Only dimensions named by the fixed scope | Distinct known senders |
| `telemetry` | None | Network, node, and metric | Samples, sums, minima, maxima, and unit |
| `coverage` | None | Source | Connected, limited, gap, unknown, unrecorded, and loss durations, plus dropped records |

Use the exact dimension names returned in `dimensions` to filter a family. A dimension that a family or scope did not retain returns `statistics_dimension_unavailable`. No approximation fills a missing dimension. The response includes each measure's combination rule and additivity. Daily distinct counts are computed from detail. Distinct counts cannot be added across hours, days, or overlapping scopes. Settings revision remains explicitly `unknown` until collection supports it.

Bucket metadata distinguishes missing records, open or final state, outdated computation, detail restriction, recorded loss, and late changes. Finalization waits at least 48 hours and for proven settlement. A missing bucket is not a zero-activity bucket. Coverage describes configured observers and their recorded gaps, rather than RF coverage of the whole mesh. A closed bucket computed before its end becomes outdated and is recomputed even without new observations. Every source recorded on a UTC day has a coverage row in each of that day's hours, including fully unrecorded hours, so additive hourly durations agree with the day. Days without any recorded source do not invent a roster. Signal bins exclude unknown measurements and retain the relevant denominators.

## Metadata downloads

`GET /api/v1/exports/{kind}` requires both `admin` and `observe:read`. Kinds are `nodes`, `traffic`, `receptions`, `links`, and `summary`; format is `csv` or `ndjson`. Detail exports use the supported workspace selectors. A reception export also requires `packet`. Summary exports require the family and UTC bucket selection.

An export contains one page of at most 500 rows and 4 MiB, fixed metadata columns, and a fixed attachment filename. It excludes payloads, raw frames, credentials, and channel keys. CSV text is neutralized against spreadsheet formulas. Summary rows include their bucket state, completeness, currentness, and late changes. Missing buckets without a summary record appear in the JSON statistics response, rather than as invented zero rows in the export.

Detail cursors retain the initial maintenance revision as well as the observation sequence. Partial detail reduction or retirement marks every subsequent page as changed even when no new event was committed. Legacy detail cursors remain usable but conservatively report changes.

`X-Next-Cursor` indicates more matching rows. Request the next page with the same selection and cursor. `X-Data-Cursor` and `X-Changed-Since-Start` describe the returned page. Export audit records describe a completed server response preparation, not proof that a client saved the file.

## Retention and recovery

The fenced worker maintains one bucket, bounded pruning batch, or partition-retirement phase per step. New work retains its share of worker time. It prunes nonpartitioned dependencies, compacts receipt payloads without losing exact retry digests, and preserves metadata baselines, referenced position fixes, ordered cache anchors, pending work, active request windows, and permanent fixture keys.

A daily history partition is eligible only after 90 days, its 25 hourly/daily buckets and the next day's 25 dependent buckets are final, the 72-hour-20-minute same-packet lookback is beyond the late-admission floor, and the cache and metadata prerequisites are satisfied. Concurrent detach uses an independent autocommit connection, records its phase durably, and resumes interrupted detach finalization. A clock discontinuity suspends age-based actions. A failed prerequisite delays retirement; it never permits early deletion or invented summary completeness.

## Repeatable sizing limits

Hourly and daily summaries remain long-term data. The owned 90-day, 300-node,
54,000-observation workload enforces 512 MiB total physical schema, 160 MiB summaries,
and 10 KiB per observation. It includes retained receipts, recent payloads, finished work,
packet keys, read facts, summaries, and indexes, but excludes WAL and reusable space from
prior deletes. A separate 300-observation real admission/projection burst enforces at least
20 admissions per second and at most 30 seconds total and maximum monotonic queue lag.
These limits and the unchanged query/upgrade-memory ceilings are specified in the
[runtime contract](../docs/architecture/runtime-and-operations.md). The milestone result
records actual measurements and acceptance; these fixtures do not establish production
capacity.
