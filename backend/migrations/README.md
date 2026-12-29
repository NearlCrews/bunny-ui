# Foundation migrations

Run `bunnyui.storage.migrations.migrate(database)` from the composition root.
The migration runner provides one PostgreSQL connection, takes a transaction
advisory lock, and applies explicit Alembic revisions in that transaction. The
environment imports the authentication metadata when available. It never creates
an owner or password, and application startup never calls `create_all`.

The authoritative expected head revision is `SCHEMA_REVISION` in
`backend/src/bunnyui/storage/database.py`, matching the single Alembic head
under `backend/migrations/versions/`. Foundation revisions establish durable
work, fixture projections, runtime state, the UI event table, authentication,
workspace replay records, and configured MQTT and direct source tables.
Processes remain not ready when the installed revision differs from
`SCHEMA_REVISION`. Upgrade recovery uses the pre-upgrade backup rather than
down migrations. The initial epoch is a UUID, the sequence is an ordinary
transactionally updated row counter, and transmissions begin paused. A database
sequence is deliberately not used for event IDs because sequence increments
survive rollback.

Dependency metadata checked December 23, 2026: SQLAlchemy 2.1.10, Alembic 1.20.1,
and Psycopg with binary extras 3.3.11, pinned by the root lock. Current primary
references were retrieved through Context7 before implementation:

- [SQLAlchemy PostgreSQL isolation](https://docs.sqlalchemy.org/en/21/dialects/postgresql.html#transaction-isolation-level).
- [Alembic shared-connection transactions](https://alembic.sqlalchemy.org/en/latest/cookbook.html#sharing-a-connection-across-one-or-more-programmatic-migration-commands).
- [Psycopg binary installation](https://www.psycopg.org/psycopg3/docs/basic/install.html).
- [PostgreSQL advisory locks](https://www.postgresql.org/docs/19/explicit-locking.html#ADVISORY-LOCKS).
- [PostgreSQL repeatable read](https://www.postgresql.org/docs/19/transaction-iso.html#XACT-REPEATABLE-READ).
