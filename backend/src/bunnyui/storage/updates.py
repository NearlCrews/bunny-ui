"""Store whether to look for updates, and which release a person skipped."""

from collections.abc import Callable
from datetime import datetime

from bunnyui.domain.observations import utc_now
from bunnyui.domain.updates import UpdateError, UpdateSettings
from bunnyui.storage.audited_changes import change_once
from bunnyui.storage.database import Database
from bunnyui.storage.owner_operations import is_any_active
from bunnyui.storage.update_tables import UpdateSettingsRow
from sqlalchemy.orm import Session

UPDATE_LOCK = 478033288752


class PostgresUpdateRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def settings(self) -> UpdateSettings:
        with self._database.session() as session:
            row = session.get_one(UpdateSettingsRow, 1)
            return UpdateSettings(row.revision, row.check_enabled, row.skipped_version)

    def save(
        self,
        revision: int,
        check_enabled: bool,
        skipped_version: str | None,
        actor: str,
        request_key: str,
    ) -> None:
        def apply(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get_one(UpdateSettingsRow, 1, with_for_update=True)
            if row.revision != revision:
                raise UpdateError("revision_conflict", 409)
            switched = row.check_enabled != check_enabled
            row.check_enabled, row.skipped_version = check_enabled, skipped_version
            row.revision += 1
            if switched:
                return "check", "on" if check_enabled else "off"
            return "version", f"skipped {skipped_version}" if skipped_version else "shown"

        change_once(
            self._database,
            self._clock,
            UPDATE_LOCK,
            "update.settings",
            actor,
            request_key,
            [revision, check_enabled, skipped_version],
            apply,
        )

    def record_start(self, version: str, actor: str, request_key: str) -> bool:
        """Write down who starts an update, unless that would cut off a change of a radio.

        A repeated request checks nothing, so it must not start anything. It returns false.
        """
        fresh = False

        def apply(session: Session, now: datetime) -> tuple[str, str]:
            nonlocal fresh
            if is_any_active(session, now):
                raise UpdateError("update_radio_busy", 409)
            fresh = True
            return "version", f"asked for {version}"

        change_once(
            self._database,
            self._clock,
            UPDATE_LOCK,
            "update.start",
            actor,
            request_key,
            [version],
            apply,
        )
        return fresh
