"""The checks of radios that have no source yet."""

from datetime import datetime

from bunnyui.storage.models import Base
from sqlalchemy import CheckConstraint, DateTime, Integer, LargeBinary, String
from sqlalchemy.orm import Mapped, mapped_column

TABLE_NAMES = ("radio_check",)


class RadioCheckRow(Base):
    __tablename__ = "radio_check"
    __table_args__ = (
        CheckConstraint(
            "(secret_key_id IS NULL) = (secret_ciphertext IS NULL)", name="ck_radio_check_secret"
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    actor: Mapped[str] = mapped_column(String(120), nullable=False)
    transport: Mapped[str] = mapped_column(String(10), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(253), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False)
    baudrate: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False)
    code: Mapped[str | None] = mapped_column(String(40))
    node_id: Mapped[str | None] = mapped_column(String(20))
    name: Mapped[str | None] = mapped_column(String(120))
    firmware: Mapped[str | None] = mapped_column(String(64))
    source_id: Mapped[str | None] = mapped_column(String(120))
    claimed_by: Mapped[str | None] = mapped_column(String(120))
    # The Bluetooth pairing code. Only the connectors can read it, and they remove it at once.
    secret_key_id: Mapped[str | None] = mapped_column(String(64))
    secret_ciphertext: Mapped[bytes | None] = mapped_column(LargeBinary, deferred=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
