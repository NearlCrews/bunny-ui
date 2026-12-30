"""Private, bounded metadata outbox shared by local source processes.

SQLite supplies atomic receipt admission and deletion across source processes.
Only the normalized whitelist used for PostgreSQL admission crosses this file.
The configured budget counts serialized records; SQLite indexes and its bounded
transaction journal require additional filesystem headroom.
"""

import json
import os
import sqlite3
import stat
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

from bunnyui.domain.ingestion import IngestionDelivery
from bunnyui.domain.observation_codec import decode_observation, encode_observation
from bunnyui.domain.observations import utc_now

EVICTION_QUERY = (
    "SELECT seq,source,received,size FROM records WHERE priority<=? ORDER BY priority,seq LIMIT 1"
)
# Periodic measurements that the next report replaces. Pressure drops them first.
OPTIONAL_PACKET_TYPES = frozenset({"telemetry", "local_status"})
QUARANTINE_REASONS = frozenset({"restore_quarantine", "receipt_conflict"})


class SpoolError(Exception):
    def __init__(self) -> None:
        super().__init__("private observation spool is unavailable")


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) & 0o077
    ):
        raise SpoolError


@dataclass(frozen=True)
class SpoolStats:
    records: int
    bytes: int
    dropped: int


class ObservationSpool:
    def __init__(
        self,
        directory: Path,
        *,
        maximum_bytes: int = 512 * 1024 * 1024,
        maximum_age: timedelta = timedelta(hours=24),
        epoch: str | None = None,
        lock_timeout: float = 2.0,
    ) -> None:
        if maximum_bytes < 1024 or not timedelta(0) < maximum_age <= timedelta(hours=24):
            raise ValueError("invalid observation spool bounds")
        private_directory(directory)
        self.path = directory / "observations.sqlite3"
        self.maximum_bytes, self.maximum_age = maximum_bytes, maximum_age
        self.epoch, self.lock_timeout = epoch, lock_timeout
        descriptor = os.open(
            self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
        )
        try:
            info = os.fstat(descriptor)
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) & 0o077
            ):
                raise SpoolError
        finally:
            os.close(descriptor)
        try:
            with self._connect() as connection:
                connection.executescript(
                    "CREATE TABLE IF NOT EXISTS records ("
                    "seq INTEGER PRIMARY KEY, source TEXT NOT NULL, receipt TEXT NOT NULL, "
                    "received TEXT NOT NULL, priority INTEGER NOT NULL, payload TEXT NOT NULL, "
                    "size INTEGER NOT NULL, dedup TEXT NOT NULL, UNIQUE(source, receipt));"
                    "CREATE INDEX IF NOT EXISTS spool_age ON records(received);"
                    "CREATE INDEX IF NOT EXISTS spool_duplicates ON records(dedup);"
                    "CREATE INDEX IF NOT EXISTS spool_duplicate_window ON records(dedup,received);"
                    "CREATE INDEX IF NOT EXISTS spool_eviction ON records(priority,seq);"
                    "CREATE TABLE IF NOT EXISTS drops (source TEXT PRIMARY KEY, "
                    "count INTEGER NOT NULL, since TEXT NOT NULL, until TEXT NOT NULL);"
                    "CREATE TABLE IF NOT EXISTS budget (id INTEGER PRIMARY KEY, bytes INTEGER);"
                    "INSERT OR IGNORE INTO budget VALUES (1, 0);"
                    "CREATE TABLE IF NOT EXISTS loss_receipts (id TEXT PRIMARY KEY, "
                    "source TEXT NOT NULL, epoch TEXT, since TEXT NOT NULL, until TEXT NOT NULL, "
                    "count INTEGER NOT NULL, reason TEXT NOT NULL, sealed INTEGER NOT NULL);"
                    "CREATE TABLE IF NOT EXISTS spool_upgrades (name TEXT PRIMARY KEY);"
                )
                connection.execute("BEGIN IMMEDIATE")
                if (
                    connection.execute(
                        "SELECT 1 FROM spool_upgrades WHERE name='loss_receipts'"
                    ).fetchone()
                    is None
                ):
                    for source, count, since, until in connection.execute(
                        "SELECT source,count,since,until FROM drops"
                    ).fetchall():
                        self._gap(
                            connection,
                            source,
                            since,
                            (datetime.fromisoformat(until) + timedelta(microseconds=1)).isoformat(),
                            count,
                            "spool_evicted",
                        )
                    connection.execute("INSERT INTO spool_upgrades VALUES ('loss_receipts')")
        except sqlite3.Error:
            raise SpoolError from None

    @contextmanager
    def _connect(self) -> Generator[sqlite3.Connection]:
        connection = sqlite3.connect(
            self.path, timeout=self.lock_timeout, isolation_level="IMMEDIATE"
        )
        try:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("PRAGMA journal_mode=DELETE")
            with connection:
                yield connection
        finally:
            connection.close()

    def _drop(
        self,
        connection: sqlite3.Connection,
        source: str,
        received: str,
        reason: str = "spool_evicted",
    ) -> None:
        connection.execute(
            "INSERT INTO drops VALUES (?, 1, ?, ?) ON CONFLICT(source) DO UPDATE SET "
            "count=count+1, since=MIN(since,excluded.since), until=MAX(until,excluded.until)",
            (source, received, received),
        )
        self._gap(
            connection,
            source,
            received,
            (datetime.fromisoformat(received) + timedelta(microseconds=1)).isoformat(),
            1,
            reason,
        )

    def _gap(
        self,
        connection: sqlite3.Connection,
        source: str,
        since: str,
        until: str,
        count: int,
        reason: str,
    ) -> None:
        row = connection.execute(
            "SELECT id FROM loss_receipts WHERE source=? AND epoch IS ? "
            "AND reason=? AND sealed=0 LIMIT 1",
            (source, self.epoch, reason),
        ).fetchone()
        if row:
            connection.execute(
                "UPDATE loss_receipts SET count=count+?,since=MIN(since,?),until=MAX(until,?) "
                "WHERE id=?",
                (count, since, until, row[0]),
            )
        else:
            connection.execute(
                "INSERT INTO loss_receipts VALUES (?,?,?,?,?,?,?,0)",
                (uuid4().hex, source, self.epoch, since, until, count, reason),
            )

    def _expire(self, connection: sqlite3.Connection) -> None:
        threshold = (utc_now() - self.maximum_age).isoformat()
        expired = connection.execute(
            "SELECT seq,source,received,size FROM records WHERE received < ?", (threshold,)
        ).fetchall()
        for seq, source, received, size in expired:
            self._drop(connection, source, received, "spool_expired")
            connection.execute("DELETE FROM records WHERE seq=?", (seq,))
            connection.execute("UPDATE budget SET bytes=bytes-? WHERE id=1", (size,))

    def append(self, delivery: IngestionDelivery) -> bool:
        data: dict[str, Any] = asdict(delivery)
        data["observation"] = encode_observation(delivery.observation)
        payload = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
        size = len(payload.encode())
        priority = 0 if delivery.observation.packet_type in OPTIONAL_PACKET_TYPES else 2
        observation = delivery.observation
        dedup = json.dumps(
            (
                delivery.network_id,
                observation.native_sender,
                observation.packet_id,
                observation.fingerprint_kind,
                observation.fingerprint,
            )
        )
        if observation.protocol == "meshcore":
            # A pressure preference only, never receipt deduplication. MeshCore has
            # no packet ID. Separate its content hints from legacy Meshtastic keys.
            dedup = json.dumps(
                (
                    "meshcore",
                    delivery.network_id,
                    "traffic"
                    if observation.ingest_class in {"live", "delayed"}
                    else observation.ingest_class,
                    observation.fingerprint_kind,
                    observation.fingerprint,
                )
            )
        at = delivery.observation.received_at.isoformat()
        try:
            with self._connect() as connection:
                # Acquire the write reservation before reading the shared budget.
                connection.execute("BEGIN IMMEDIATE")
                self._expire(connection)
                old = connection.execute(
                    "SELECT payload FROM records WHERE source=? AND receipt=?",
                    (delivery.source_id, delivery.receipt_id),
                ).fetchone()
                if old is not None:
                    if old[0] != payload:
                        raise SpoolError
                    return True
                duplicate = False
                if priority == 2 and observation.protocol == "meshcore":
                    if observation.ingest_class in {"live", "delayed"}:
                        # Never favor an arbitrarily old, repeated message for
                        # eviction. The projector alone decides logical grouping.
                        window = timedelta(minutes=2)
                        duplicate = (
                            connection.execute(
                                "SELECT 1 FROM records WHERE dedup=? AND received BETWEEN ? AND ? "
                                "LIMIT 1",
                                (
                                    dedup,
                                    (observation.received_at - window).isoformat(),
                                    (observation.received_at + window).isoformat(),
                                ),
                            ).fetchone()
                            is not None
                        )
                elif priority == 2 and observation.packet_id != 0:
                    duplicate = (
                        connection.execute(
                            "SELECT 1 FROM records WHERE dedup=? LIMIT 1", (dedup,)
                        ).fetchone()
                        is not None
                    )
                if duplicate:
                    priority = 1
                if at < (utc_now() - self.maximum_age).isoformat() or size > self.maximum_bytes:
                    self._drop(
                        connection,
                        delivery.source_id,
                        at,
                        "spool_expired"
                        if at < (utc_now() - self.maximum_age).isoformat()
                        else "spool_evicted",
                    )
                    return False
                used = connection.execute("SELECT bytes FROM budget WHERE id=1").fetchone()[0]
                if used + size > self.maximum_bytes:
                    connection.execute("SAVEPOINT eviction")
                while used + size > self.maximum_bytes:
                    victim = connection.execute(EVICTION_QUERY, (priority,)).fetchone()
                    if victim is None:
                        # Preserve the existing receipts when their space cannot admit this one.
                        connection.execute("ROLLBACK TO eviction")
                        self._drop(connection, delivery.source_id, at)
                        return False
                    seq, source, received, amount = victim
                    self._drop(connection, source, received)
                    connection.execute("DELETE FROM records WHERE seq=?", (seq,))
                    connection.execute("UPDATE budget SET bytes=bytes-? WHERE id=1", (amount,))
                    used -= amount
                connection.execute(
                    "INSERT INTO records(source,receipt,received,priority,payload,size,dedup) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (delivery.source_id, delivery.receipt_id, at, priority, payload, size, dedup),
                )
                connection.execute("UPDATE budget SET bytes=bytes+? WHERE id=1", (size,))
                return True
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def pending(
        self, source_id: str, generation: int, limit: int = 128
    ) -> tuple[IngestionDelivery, ...]:
        if not 1 <= limit <= 256:
            raise ValueError("invalid spool read limit")
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._expire(connection)
                rows = connection.execute(
                    "SELECT payload FROM records WHERE source=? ORDER BY seq LIMIT ?",
                    (source_id, limit),
                ).fetchall()
                deliveries: list[IngestionDelivery] = []
                for (raw,) in rows:
                    data = json.loads(raw)
                    if self.epoch is not None and data.get("restore_epoch") != self.epoch:
                        self._quarantine(
                            connection, data["source_id"], data["receipt_id"], "restore_quarantine"
                        )
                        continue
                    data["observation"] = decode_observation(data["observation"])
                    deliveries.append(
                        replace(IngestionDelivery(**data), generation=generation, delayed=True)
                    )
                return tuple(deliveries)
        except sqlite3.Error, OSError, ValueError, TypeError, KeyError:
            raise SpoolError from None

    def _quarantine(
        self, connection: sqlite3.Connection, source: str, receipt: str, reason: str
    ) -> None:
        row = connection.execute(
            "SELECT size,received FROM records WHERE source=? AND receipt=?", (source, receipt)
        ).fetchone()
        if row is not None:
            size, received = row
            self._drop(connection, source, received, reason)
            connection.execute(
                "DELETE FROM records WHERE source=? AND receipt=?", (source, receipt)
            )
            connection.execute("UPDATE budget SET bytes=bytes-? WHERE id=1", (size,))

    def quarantine(self, item: IngestionDelivery, reason: str = "restore_quarantine") -> None:
        """Remove one stored receipt and count its loss in the same transaction."""
        if reason not in QUARANTINE_REASONS:
            raise ValueError("invalid spool quarantine reason")
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._quarantine(connection, item.source_id, item.receipt_id, reason)
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def record_gap(
        self,
        source_id: str,
        since: datetime,
        until: datetime,
        count: int,
        reason: str,
        gap_id: str | None = None,
    ) -> None:
        if (
            count < 1
            or until <= since
            or reason
            not in {
                "spool_unavailable",
                "queue_full",
                "transport_limited",
                "initial_catalog_limited",
                "snapshot_queue_limited",
            }
        ):
            raise ValueError("invalid spool loss interval")
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                if gap_id is None:
                    self._gap(
                        connection, source_id, since.isoformat(), until.isoformat(), count, reason
                    )
                else:
                    values = (
                        source_id,
                        self.epoch,
                        since.isoformat(),
                        until.isoformat(),
                        count,
                        reason,
                    )
                    previous = connection.execute(
                        "SELECT source,epoch,since,until,count,reason FROM loss_receipts "
                        "WHERE id=?",
                        (gap_id,),
                    ).fetchone()
                    if previous is not None and previous != values:
                        raise SpoolError
                    connection.execute(
                        "INSERT OR IGNORE INTO loss_receipts VALUES (?,?,?,?,?,?,?,1)",
                        (gap_id, *values),
                    )
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def gaps(self, limit: int = 128) -> tuple[dict[str, Any], ...]:
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                self._expire(connection)
                rows = connection.execute(
                    "SELECT id,source,epoch,since,until,count,reason FROM loss_receipts "
                    "ORDER BY since,id LIMIT ?",
                    (limit,),
                ).fetchall()
                result: list[dict[str, Any]] = []
                for id, source, epoch, since, until, count, reason in rows:
                    if self.epoch is not None and epoch != self.epoch:
                        connection.execute("DELETE FROM loss_receipts WHERE id=?", (id,))
                        id, epoch, reason = uuid4().hex, self.epoch, "restore_quarantine"
                        connection.execute(
                            "INSERT INTO loss_receipts VALUES (?,?,?,?,?,?,?,1)",
                            (id, source, epoch, since, until, count, reason),
                        )
                    connection.execute("UPDATE loss_receipts SET sealed=1 WHERE id=?", (id,))
                    result.append(
                        dict(
                            gap_id=id,
                            source_id=source,
                            restore_epoch=epoch,
                            since=since,
                            until=until,
                            count=count,
                            reason=reason,
                        )
                    )
                return tuple(result)
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def acknowledge_gap(self, gap_id: str) -> None:
        try:
            with self._connect() as connection:
                connection.execute("DELETE FROM loss_receipts WHERE id=?", (gap_id,))
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def acknowledge(self, source_id: str, receipt_id: str) -> None:
        try:
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                row = connection.execute(
                    "SELECT size FROM records WHERE source=? AND receipt=?", (source_id, receipt_id)
                ).fetchone()
                if row is not None:
                    connection.execute(
                        "DELETE FROM records WHERE source=? AND receipt=?", (source_id, receipt_id)
                    )
                    connection.execute("UPDATE budget SET bytes=bytes-? WHERE id=1", (row[0],))
        except sqlite3.Error, OSError:
            raise SpoolError from None

    def stats(self, source_id: str) -> SpoolStats:
        try:
            with self._connect() as connection:
                count, size = connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(size),0) FROM records WHERE source=?",
                    (source_id,),
                ).fetchone()
                dropped = connection.execute(
                    "SELECT count FROM drops WHERE source=?", (source_id,)
                ).fetchone()
                return SpoolStats(count, size, dropped[0] if dropped else 0)
        except sqlite3.Error, OSError:
            raise SpoolError from None
