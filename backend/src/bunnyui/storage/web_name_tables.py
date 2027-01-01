"""The one name of the web page on the tailnet, and what is reported about it."""

from datetime import datetime
from typing import Any

from bunnyui.storage.models import Base
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column


class WebNameRow(Base):
    __tablename__ = "web_name"
    __table_args__ = (CheckConstraint("id = 1", name="ck_web_name_singleton"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(63), nullable=False)
    # The last press that asked for a sign-in. A restored database has another epoch, so a
    # press from a backup starts nothing.
    sign_in_revision: Mapped[int | None] = mapped_column(Integer)
    sign_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sign_in_epoch: Mapped[str | None] = mapped_column(String(36))
    removing_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class WebNameStatusRow(Base):
    """The report can contain a link that adds BunnyUI to a network, so no backup has it."""

    __tablename__ = "web_name_status"
    id: Mapped[int] = mapped_column(
        ForeignKey("web_name.id", ondelete="CASCADE"), primary_key=True, autoincrement=False
    )
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    reported_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
