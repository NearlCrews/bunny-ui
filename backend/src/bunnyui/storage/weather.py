"""Store weather sites and the answers of the provider, within a share of the disk limit."""

from collections.abc import Callable, Collection
from datetime import UTC, datetime, timedelta
from itertools import groupby
from uuid import uuid7

from bunnyui.domain.analysis import AnalysisError, Metric
from bunnyui.domain.observations import utc_now
from bunnyui.domain.retention import DEFAULT_STORAGE_LIMIT, StorageStage, pressure_for_stage
from bunnyui.domain.weather import (
    DAY,
    MAX_SITES,
    RATE_LIMITED,
    WEATHER_LIFETIME,
    Batch,
    Claim,
    Place,
    Product,
    SiteStatus,
    WeatherError,
    WeatherSettings,
    WeatherSite,
    WeatherState,
    due,
    known_parts,
    retry_at,
)
from bunnyui.domain.workspace import TimeRange
from bunnyui.storage.audited_changes import change_once
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.retention_tables import StoragePolicyRow, StoragePressureRow
from bunnyui.storage.weather_tables import (
    WeatherAttemptRow,
    WeatherBatchRow,
    WeatherSettingsRow,
    WeatherSiteRow,
)
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

WEATHER_LOCK = 478033288749
# Weather stops growing at this share of the disk limit, before it can displace mesh history.
SHARE_PERCENT = 2
# Deleted rows leave space inside the table, which keeps its size. Weather goes on when its
# rows fill less than this part of its share, and the new rows use that space.
RESUME_PERCENT = 75
# A request ends within 30 seconds. After this time, its process is gone.
CLAIM_TIME = timedelta(minutes=2)


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _site(row: WeatherSiteRow) -> WeatherSite:
    return WeatherSite(
        row.id,
        row.name,
        Place(row.latitude, row.longitude),
        row.revision,
        row.created_at.astimezone(UTC),
        _utc(row.checked_at),
        row.code,
    )


def _batch(row: WeatherBatchRow) -> Batch:
    return Batch(
        Product(row.product),
        row.provider,
        row.model,
        row.cell,
        _utc(row.issued_at),
        row.acquired_at.astimezone(UTC),
        row.since.astimezone(UTC),
        {Metric(name): tuple(values) for name, values in row.values.items()},
    )


def storage_limited(session: Session) -> bool:
    """Say whether the disk limit stops optional history, such as weather and new questions."""
    stage = session.scalar(select(StoragePressureRow.stage).where(StoragePressureRow.id == 1))
    if stage is None:
        return False
    pressure = pressure_for_stage(StorageStage(stage), free_space_known=True)
    return not pressure.retain_optional_telemetry


def _paused(session: Session) -> str | None:
    if storage_limited(session):
        return "weather_storage_limited"
    limit = session.scalar(select(StoragePolicyRow.limit_bytes)) or DEFAULT_STORAGE_LIMIT
    share = limit * SHARE_PERCENT // 100
    if (session.scalar(text("SELECT pg_total_relation_size('weather_batch')")) or 0) < share:
        return None
    used = session.scalar(select(func.sum(func.pg_column_size(WeatherBatchRow.values)))) or 0
    return "weather_storage_full" if used * 100 >= share * RESUME_PERCENT else None


def _allowed(session: Session, moment: datetime) -> bool:
    """Say whether an administrator and the provider permit a request at this moment."""
    settings = session.get(WeatherSettingsRow, 1)
    return (
        settings is not None
        and settings.enabled
        and (settings.quiet_until is None or settings.quiet_until <= moment)
    )


def read_sites(session: Session) -> tuple[WeatherSite, ...]:
    rows = session.scalars(select(WeatherSiteRow).order_by(WeatherSiteRow.name, WeatherSiteRow.id))
    return tuple(_site(row) for row in rows)


def read_batches(
    session: Session, sites: Collection[str], window: TimeRange, cutoff: datetime
) -> dict[str, tuple[Batch, ...]]:
    """Read what was known at the cutoff about a time. A later answer never appears here."""
    found: dict[str, list[Batch]] = {site: [] for site in sites}
    # A value for the last hour can stand in the next batch, at the end of its hour.
    rows = session.scalars(
        select(WeatherBatchRow)
        .where(
            WeatherBatchRow.site_id.in_(sites),
            WeatherBatchRow.until > window.since,
            WeatherBatchRow.since <= window.until,
            WeatherBatchRow.stored_at <= cutoff,
        )
        .order_by(WeatherBatchRow.since, WeatherBatchRow.id)
    )
    for row in rows:
        found[row.site_id].append(_batch(row))
    return {site: tuple(batches) for site, batches in found.items()}


def weather_offered(session: Session) -> bool:
    """Say whether a question may use weather: it is on, and there is a site."""
    settings = session.get(WeatherSettingsRow, 1)
    return (
        settings is not None
        and settings.enabled
        and session.scalar(select(WeatherSiteRow.id).limit(1)) is not None
    )


class PostgresWeatherFeed:
    """What the connectors process reads and adds."""

    def __init__(
        self,
        database: Database,
        clock: Callable[[], datetime] = utc_now,
        schedule: Callable[[], datetime] | None = None,
    ) -> None:
        """Set the time of the weather, and the one of the requests if it is another.

        The clock of the authored replay stands still, and a wait must end there too.
        """
        self._database, self._clock, self._schedule = database, clock, schedule or clock

    def claim(self) -> Claim | None:
        """Take one request. The lock is the one of an administrator's changes."""
        with self._database.session() as session:
            session.execute(select(func.pg_advisory_xact_lock(WEATHER_LOCK)))
            now, moment = self._clock(), self._schedule()
            if not _allowed(session, moment) or _paused(session) is not None:
                return None
            waiting = {
                (site, product)
                for site, product in session.execute(
                    select(WeatherAttemptRow.site_id, WeatherAttemptRow.product).where(
                        WeatherAttemptRow.next_at > moment
                    )
                )
            }
            issued, days = _stored(session, now - WEATHER_LIFETIME)
            # The site that has waited longest comes first.
            sites = session.scalars(
                select(WeatherSiteRow).order_by(
                    WeatherSiteRow.checked_at.asc().nulls_first(), WeatherSiteRow.id
                )
            )
            for row in sites:
                for fetch in due(issued.get(row.id, set()), days.get(row.id, set()), now):
                    if (row.id, fetch.product) not in waiting:
                        self._attempt(session, row.id, fetch.product, moment + CLAIM_TIME)
                        return Claim(row.id, Place(row.latitude, row.longitude), fetch)
            return None

    def permit(self, claim: Claim) -> bool:
        """Read directly before the request whether its place may still leave.

        Without a request, the claim ends by itself, and a later one asks again.
        """
        with self._database.session("REPEATABLE READ") as session:
            return (
                _allowed(session, self._schedule())
                and session.get(WeatherSiteRow, claim.site_id) is not None
            )

    def record(self, site_id: str, batches: Collection[Batch]) -> None:
        with self._database.session() as session:
            row = session.get(WeatherSiteRow, site_id, with_for_update={"key_share": True})
            if row is None:
                # The site was deleted during the request.
                return
            now = self._clock()
            for product, group in groupby(batches, key=lambda batch: batch.product):
                self._attempt(session, site_id, product, self._schedule(), None)
                for batch in (part for whole in group for part in known_parts(whole)):
                    session.execute(
                        insert(WeatherBatchRow)
                        .values(
                            id=str(uuid7()),
                            site_id=site_id,
                            product=product.value,
                            provider=batch.provider,
                            model=batch.model,
                            cell=batch.cell,
                            issued_at=batch.issued_at,
                            acquired_at=batch.acquired_at,
                            stored_at=now,
                            since=batch.since,
                            until=batch.until,
                            values={
                                name.value: list(listed) for name, listed in batch.values.items()
                            },
                        )
                        # The first answer stays. A repeat never changes an earlier view.
                        .on_conflict_do_nothing()
                    )
            self._checked(session, row, now)

    def fail(self, claim: Claim, error: WeatherError) -> None:
        """Wait before this product is asked for again. Another product does not wait."""
        with self._database.session() as session:
            row = session.get(WeatherSiteRow, claim.site_id, with_for_update={"key_share": True})
            again = retry_at(self._schedule(), error.retry_after)
            if error.code == RATE_LIMITED:
                # The limit counts all requests of this installation, for every site. Of two
                # refusals, the one with the longer wait counts.
                longest = func.greatest(WeatherSettingsRow.quiet_until, again)
                session.execute(update(WeatherSettingsRow).values(quiet_until=longest))
            if row is None:
                return
            self._attempt(session, claim.site_id, claim.fetch.product, again, error.code)
            self._checked(session, row, self._clock())

    @staticmethod
    def _attempt(
        session: Session, site_id: str, product: Product, next_at: datetime, *code: str | None
    ) -> None:
        """Set the time of the next request, and the result of the last one if there is one."""
        values = {"next_at": next_at, **({"code": code[0]} if code else {})}
        session.execute(
            insert(WeatherAttemptRow)
            .values(site_id=site_id, product=product.value, **values)
            .on_conflict_do_update(index_elements=["site_id", "product"], set_=values)
        )

    @staticmethod
    def _checked(session: Session, site: WeatherSiteRow, now: datetime) -> None:
        site.checked_at = now
        site.code = session.scalar(
            select(WeatherAttemptRow.code)
            .where(WeatherAttemptRow.site_id == site.id, WeatherAttemptRow.code.is_not(None))
            .order_by(WeatherAttemptRow.product)
            .limit(1)
        )


def _stored(
    session: Session, since: datetime
) -> tuple[dict[str, set[datetime]], dict[str, set[datetime]]]:
    """List the starts of the stored forecasts, and the stored days of the reanalysis."""
    issued: dict[str, set[datetime]] = {}
    days: dict[str, set[datetime]] = {}
    for site_id, product, first, until in session.execute(
        select(
            WeatherBatchRow.site_id,
            WeatherBatchRow.product,
            WeatherBatchRow.since,
            WeatherBatchRow.until,
        ).where(WeatherBatchRow.until > since)
    ):
        start = first.astimezone(UTC)
        if product == Product.FORECAST:
            issued.setdefault(site_id, set()).add(start)
        else:
            days.setdefault(site_id, set()).update(
                start + index * DAY for index in range((until - start) // DAY)
            )
    return issued, days


class PostgresWeatherRepository:
    """What an administrator sets, and what the screens show about it."""

    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def state(self) -> WeatherState:
        with self._database.session("REPEATABLE READ") as session:
            row = session.get(WeatherSettingsRow, 1)
            settings = (
                WeatherSettings(row.revision, row.enabled) if row is not None else WeatherSettings()
            )
            stored = {
                (site, product): (first, last, issued)
                for site, product, first, last, issued in session.execute(
                    select(
                        WeatherBatchRow.site_id,
                        WeatherBatchRow.product,
                        func.min(WeatherBatchRow.since),
                        func.max(WeatherBatchRow.until),
                        func.max(WeatherBatchRow.issued_at),
                    ).group_by(WeatherBatchRow.site_id, WeatherBatchRow.product)
                )
            }
            none = (None, None, None)
            sites: list[SiteStatus] = []
            for site in read_sites(session):
                _, ahead, issued = stored.get((site.id, Product.FORECAST.value), none)
                first, last, _ = stored.get((site.id, Product.REANALYSIS.value), none)
                sites.append(SiteStatus(site, _utc(issued), _utc(ahead), _utc(first), _utc(last)))
            runtime = session.get(RuntimeState, 1)
            return WeatherState(
                settings,
                tuple(sites),
                runtime is not None and runtime.fixture_mode,
                _paused(session) if settings.enabled else None,
            )

    def save(self, revision: int, enabled: bool, actor: str, request_key: str) -> None:
        def apply(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get(WeatherSettingsRow, 1)
            if (row.revision if row is not None else 0) != revision:
                raise AnalysisError("revision_conflict", 409)
            if row is None:
                row = WeatherSettingsRow(id=1)
                session.add(row)
            row.enabled, row.revision = enabled, revision + 1
            return "weather", "on" if enabled else "off"

        self._change("weather.settings", actor, request_key, [revision, enabled], apply)

    def add_site(self, name: str, place: Place, actor: str, request_key: str) -> str:
        def apply(session: Session, now: datetime) -> tuple[str, str]:
            names = set(session.scalars(select(WeatherSiteRow.name)))
            if name in names:
                raise AnalysisError("weather_site_exists", 409)
            if len(names) >= MAX_SITES:
                raise AnalysisError("weather_site_limit", 409)
            id = str(uuid7())
            session.add(
                WeatherSiteRow(
                    id=id,
                    name=name,
                    latitude=place.latitude,
                    longitude=place.longitude,
                    revision=1,
                    created_at=now,
                )
            )
            return id, "added"

        request = [name, place.latitude, place.longitude]
        return self._change("weather.site.add", actor, request_key, request, apply)

    def rename_site(
        self, site_id: str, name: str, revision: int, actor: str, request_key: str
    ) -> None:
        def apply(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get(WeatherSiteRow, site_id)
            if row is None:
                raise AnalysisError("weather_site_not_found", 404)
            if row.revision != revision:
                raise AnalysisError("revision_conflict", 409)
            taken = select(WeatherSiteRow.id).where(
                WeatherSiteRow.name == name, WeatherSiteRow.id != site_id
            )
            if session.scalar(taken) is not None:
                raise AnalysisError("weather_site_exists", 409)
            row.name, row.revision = name, revision + 1
            return site_id, "renamed"

        self._change("weather.site.rename", actor, request_key, [site_id, name, revision], apply)

    def delete_site(self, site_id: str, actor: str, request_key: str) -> None:
        """Delete a site with its history."""

        def apply(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get(WeatherSiteRow, site_id)
            if row is None:
                raise AnalysisError("weather_site_not_found", 404)
            session.delete(row)
            return site_id, "deleted"

        self._change("weather.site.delete", actor, request_key, [site_id], apply)

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[Session, datetime], tuple[str, str]],
    ) -> str:
        return change_once(
            self._database, self._clock, WEATHER_LOCK, action, actor, request_key, request, apply
        )
