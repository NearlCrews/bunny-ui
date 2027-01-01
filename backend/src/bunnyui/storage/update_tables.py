"""The one row with the decisions about updates."""

from bunnyui.storage.models import Base
from sqlalchemy import Boolean, CheckConstraint, Integer, String
from sqlalchemy.orm import Mapped, mapped_column


class UpdateSettingsRow(Base):
    __tablename__ = "update_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_update_settings_singleton"),
        CheckConstraint("revision >= 0", name="ck_update_settings_revision"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    revision: Mapped[int] = mapped_column(Integer, nullable=False)
    check_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False)
    skipped_version: Mapped[str | None] = mapped_column(String(20))
