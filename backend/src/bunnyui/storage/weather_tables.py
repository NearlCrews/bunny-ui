"""Weather sites, and the hourly values that a provider returned for them."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

_TIME = DateTime(timezone=True)
_KNOWN_PRODUCT = "product IN ('forecast', 'reanalysis')"


class WeatherSettingsRow(Base):
    __tablename__ = "weather_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # The provider asked for a pause, which holds for every site.
    quiet_until: Mapped[datetime | None] = mapped_column(_TIME)


class WeatherSiteRow(Base):
    """A site never moves. Another place is another site, so its history stays true."""

    __tablename__ = "weather_site"
    __table_args__ = (
        CheckConstraint(
            "round(latitude::numeric, 1) = latitude::numeric "
            "AND round(longitude::numeric, 1) = longitude::numeric",
            name="ck_weather_site_rounded",
        ),
        CheckConstraint(
            "latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="ck_weather_site_place",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    name: Mapped[str] = mapped_column(String(60), nullable=False, unique=True)
    latitude: Mapped[float] = mapped_column(Float, nullable=False)
    longitude: Mapped[float] = mapped_column(Float, nullable=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    checked_at: Mapped[datetime | None] = mapped_column(_TIME)
    code: Mapped[str | None] = mapped_column(String(60))


class WeatherBatchRow(Base):
    """One answer. No account can update it, so a later forecast never replaces an earlier one."""

    __tablename__ = "weather_batch"
    __table_args__ = (
        UniqueConstraint("site_id", "product", "since", name="uq_weather_batch_start"),
        CheckConstraint(
            "(product = 'forecast') = (issued_at IS NOT NULL)", name="ck_weather_batch_issued"
        ),
        CheckConstraint(_KNOWN_PRODUCT, name="ck_weather_batch_product"),
        CheckConstraint("since < until", name="ck_weather_batch_period"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    site_id: Mapped[str] = mapped_column(
        ForeignKey("weather_site.id", ondelete="CASCADE"), nullable=False
    )
    product: Mapped[str] = mapped_column(String(20), nullable=False)
    provider: Mapped[str] = mapped_column(String(40), nullable=False)
    model: Mapped[str] = mapped_column(String(40), nullable=False)
    cell: Mapped[str] = mapped_column(String(40), nullable=False)
    issued_at: Mapped[datetime | None] = mapped_column(_TIME)
    acquired_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    # A view of an earlier moment contains only what was stored by then.
    stored_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    since: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    until: Mapped[datetime] = mapped_column(_TIME, nullable=False, index=True)
    # Lists of hourly values by metric. An hour without a value is null.
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)


class WeatherAttemptRow(Base):
    """When a product of a site may be asked for, so that two processes never ask at once."""

    __tablename__ = "weather_attempt"
    __table_args__ = (CheckConstraint(_KNOWN_PRODUCT, name="ck_weather_attempt_product"),)
    site_id: Mapped[str] = mapped_column(
        ForeignKey("weather_site.id", ondelete="CASCADE"), primary_key=True
    )
    product: Mapped[str] = mapped_column(String(20), primary_key=True)
    next_at: Mapped[datetime] = mapped_column(_TIME, nullable=False)
    # Why the last request failed, if it did.
    code: Mapped[str | None] = mapped_column(String(60))
