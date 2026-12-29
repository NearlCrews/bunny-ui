# Retention and SQL query implementation research

Checked December 24, 2026. The existing PostgreSQL 19, SQLAlchemy 2.1, Python, and FastAPI baseline remains in place. No dependency or runtime-floor change is proposed by this work.

Context7 was consulted before using the relevant APIs. Its SQLAlchemy results served current upstream documentation rather than a separately indexed copy of pinned 2.1.10. Functional compatibility must therefore be established by the pinned integration suite.

- [SQLAlchemy server-side result buffering](https://docs.sqlalchemy.org/en/21/core/connections.html#using-server-side-cursors-a-k-a-stream-results): `yield_per` enables bounded batches; explicit `partitions` processing avoids materializing a complete result.
- [SQLAlchemy aggregate and window expressions](https://docs.sqlalchemy.org/en/21/tutorial/data_select.html): counts, group selection, and window ordering execute in PostgreSQL before returned detail is hydrated.
- [PostgreSQL partition maintenance](https://www.postgresql.org/docs/current/ddl-partitioning.html): concurrent detach reduces the parent lock and cannot run inside a transaction block. No default partition is present.
- [PostgreSQL ALTER TABLE](https://www.postgresql.org/docs/current/sql-altertable.html): interrupted concurrent detach can require `FINALIZE`; only one pending detach is allowed per parent. Recovery needs a durable retirement state and bounded retries.
- [PostgreSQL aggregate expressions](https://www.postgresql.org/docs/current/sql-expressions.html): filtered aggregates and distinct measures retain their explicit grouping. Daily distinct counts must be computed from detail, not summed from hourly values.
- [PostgreSQL UTC bucket functions](https://www.postgresql.org/docs/current/functions-datetime.html): `date_bin` and timezone-explicit truncation support deterministic time buckets. Workspace timeline edges retain the existing exact half-open semantics.
- [FastAPI response streaming](https://fastapi.tiangolo.com/reference/responses/): synchronous iterables and asynchronous iterables can stream responses. Export code must close each database operation promptly and distinguish completed output from an interrupted traversal.

Narrow read facts avoid repeatedly decoding complete observation JSON for SQL totals. Their projection must preserve range-dependent link selection: a query edge can split the deliveries of one logical packet. Cached-neighbor independence also depends on the selected range and cannot be replaced by a global stored flag or a simple `lag` expression.

The owned growth measurement supports retaining hourly and daily summaries long-term. The initial complete fixture measured about 392 MiB total and 138 MiB of summaries, including fixed signal bins and indexes. It exceeds the earlier partial-history 384 MiB estimate and provisional 128 MiB summary ceiling. The implementation sets explicit 512 MiB total and 160 MiB summary acceptance ceilings, with the unchanged query and Python-memory limits. The 20 GiB runtime default remains an engineering setting; summary extrapolation from this sparse single-source workload is not production sizing. The milestone result records final repeated measurements and gate status. No sustained production capacity or physical-device acceptance is inferred from these documentation checks.

The conditional upsert check used Context7's SQLAlchemy 2.1.6 documentation, the nearest returned version to the installed 2.1.10 pin. PostgreSQL `on_conflict_do_update(where=...)` excludes unchanged final buckets during a read-projection rebuild. Installed typing and real PostgreSQL regressions verify the selected syntax; the lookup does not claim documentation for an unreturned version.
