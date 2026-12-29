"""Create daily history partitions in short transactions, apart from any projection.

`CREATE TABLE ... PARTITION OF` takes an ACCESS EXCLUSIVE lock on the history table.
While it waits for one long read, every later reader queues behind it. Attaching a
prepared table needs only SHARE UPDATE EXCLUSIVE, which blocks no reader or writer.
"""

import re
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import date, timedelta

from bunnyui.storage.database import sqlstate
from sqlalchemy import text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

DAYS_AHEAD = 7
DEGRADED_BELOW_DAYS = 2
MAX_DAYS_PER_CALL = 8
LOCK_TIMEOUT_MILLISECONDS = 250
LOCK_ATTEMPTS = 3
# Lock timeout, deadlock, and statement timeout. Each leaves the connection usable.
_RETRYABLE = {"55P03", "40P01", "57014"}
_PARTITION_NAME = re.compile(r"observation_history_(\d{8})")


@dataclass(frozen=True)
class PartitionHeadroom:
    """Consecutive days after today that already have a partition."""

    days: int

    @property
    def degraded(self) -> bool:
        return self.days < DEGRADED_BELOW_DAYS

    @property
    def complete(self) -> bool:
        return self.days >= DAYS_AHEAD


def partitionable(day: date) -> bool:
    """The last calendar day has no representable upper bound."""
    return day < date.max


def scheduled_days(today: date) -> tuple[date, ...]:
    return tuple(today + timedelta(days=offset) for offset in range(DAYS_AHEAD + 1))


def partition_days(session: Session) -> frozenset[date]:
    names = session.scalars(
        text(
            "SELECT child.relname FROM pg_inherits AS link "
            "JOIN pg_class AS child ON child.oid = link.inhrelid "
            "WHERE link.inhparent = to_regclass('observation_history') "
            "AND NOT link.inhdetachpending"
        )
    )
    matches = (_PARTITION_NAME.fullmatch(name) for name in names)
    return frozenset(date.fromisoformat(match.group(1)) for match in matches if match)


def partition_headroom(session: Session, today: date) -> PartitionHeadroom:
    present = partition_days(session)
    days = 0
    while today in present and today + timedelta(days=days + 1) in present:
        days += 1
    return PartitionHeadroom(days)


def ensure_ingestion_partitions(session: Session, days: Iterable[date]) -> None:
    """Create at most eight explicit daily partitions; names come only from dates."""
    dates = tuple(sorted(set(days)))
    if len(dates) > MAX_DAYS_PER_CALL:
        raise ValueError("partition creation is limited to eight days per call")
    if partition_days(session).issuperset(dates):
        return
    connection = session.connection()
    # ONLY leaves the daily tables unlocked, so vacuuming one of them cannot delay this.
    connection.exec_driver_sql("LOCK TABLE ONLY observation_history IN SHARE UPDATE EXCLUSIVE MODE")
    # Another session can have created a day while this one waited for the lock.
    present = partition_days(session)
    for day in dates:
        if day in present:
            continue
        name, stop = f"observation_history_{day:%Y%m%d}", day + timedelta(days=1)
        connection.exec_driver_sql(
            f"CREATE TABLE {name} "
            "(LIKE observation_history INCLUDING DEFAULTS INCLUDING CONSTRAINTS)"
        )
        connection.exec_driver_sql(
            f"ALTER TABLE observation_history ATTACH PARTITION {name} "
            f"FOR VALUES FROM ('{day.isoformat()} 00:00:00+00') "
            f"TO ('{stop.isoformat()} 00:00:00+00')"
        )


def create_partitions(connection: Connection, days: Collection[date]) -> bool:
    """Commit the missing days on their own, or report that another lock prevented it."""
    for _attempt in range(LOCK_ATTEMPTS):
        try:
            with connection.begin(), Session(bind=connection) as session:
                session.execute(
                    text("SELECT set_config('lock_timeout', :limit, true)"),
                    {"limit": f"{LOCK_TIMEOUT_MILLISECONDS}ms"},
                )
                ensure_ingestion_partitions(session, days)
            return True
        except DBAPIError as error:
            if error.connection_invalidated or sqlstate(error) not in _RETRYABLE:
                raise
    return False
