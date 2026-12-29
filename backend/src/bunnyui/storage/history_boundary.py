"""Find the range of recorded summaries that maintenance has finished computing.

The range describes computation only. A final bucket can still report a coverage gap, a
loss, or late changes, and nothing here shows when collection began.
"""

from datetime import UTC, date, datetime, timedelta

from bunnyui.domain.rollups import BUCKETS_PER_DAY, ROLLUP_VERSION, BucketState, Grain
from bunnyui.domain.workspace import TimeRange
from bunnyui.storage.rollup_tables import RollupBucketRow
from sqlalchemy import Date, DateTime, and_, cast, func, or_, select
from sqlalchemy.orm import Session


def read_final_summary_range(session: Session) -> TimeRange | None:
    """Return the unbroken run of final UTC days that begins with the first recorded day.

    A day is final when all 24 hourly buckets and the daily bucket of the current version
    are final. The run ends before the first day that is open, incomplete, or missing. Without
    a final first day there is no range, although later days can be final.
    """
    buckets = (
        select(
            # A plain UTC time keeps every day 24 hours long in any session time zone.
            func.timezone("UTC", RollupBucketRow.bucket_start, type_=DateTime()).label("at"),
            RollupBucketRow.grain,
            RollupBucketRow.state,
        )
        .where(RollupBucketRow.version == ROLLUP_VERSION)
        .subquery()
    )
    at, day = buckets.c.at, cast(buckets.c.at, Date)
    # The primary key makes these starts distinct, so 25 of them are the whole day.
    expected = or_(
        and_(buckets.c.grain == Grain.HOURLY.value, at == func.date_trunc("hour", at)),
        and_(buckets.c.grain == Grain.DAILY.value, at == func.date_trunc("day", at)),
    )
    final = func.count().filter(buckets.c.state == BucketState.FINAL.value, expected)
    days = (
        select(day.label("day"), (final == BUCKETS_PER_DAY).label("final"))
        .group_by(day)
        .cte("summary_day")
    )
    first_recorded = select(func.min(days.c.day)).scalar_subquery()
    final_days = (
        select(days.c.day, func.row_number().over(order_by=days.c.day).label("place"))
        .where(days.c.final)
        .subquery()
    )
    # Before any interruption, the nth final day is n - 1 days after the first recorded day.
    # Every day after an interruption is further away than that.
    unbroken = final_days.c.day - first_recorded == final_days.c.place - 1
    first: date | None
    last: date | None
    first, last = session.execute(
        select(func.min(final_days.c.day), func.max(final_days.c.day)).where(unbroken)
    ).one()
    if first is None or last is None:
        return None
    return TimeRange(_day_start(first), _day_start(last) + timedelta(days=1))


def _day_start(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=UTC)
