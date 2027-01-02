"""Store the name of the web page on the tailnet, and the reports of the process that serves it."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

from bunnyui.domain.observations import utc_now
from bunnyui.domain.web_name import StoredWebName, WebNameError, WebNameReport
from bunnyui.storage.audited_changes import change_once, record_audit
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.publication_tables import PublicationRow
from bunnyui.storage.publications import KEEPER, PUBLICATION_LOCK
from bunnyui.storage.web_name_tables import WebNameRow, WebNameStatusRow
from sqlalchemy import and_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

TARGET = "web"
_MOMENTS = ("expires_at", "retry_at")
# The publication that leads apps to a radio through this name.
_PHONE_PORT = (PublicationRow.web_account.is_not(None), PublicationRow.retiring_since.is_(None))


def _stored(report: WebNameReport) -> dict[str, Any]:
    values = asdict(report)
    return values | {
        name: values[name].isoformat() for name in _MOMENTS if values[name] is not None
    }


def _read(values: dict[str, Any]) -> WebNameReport:
    moments: dict[str, Any] = {
        name: datetime.fromisoformat(values[name]) for name in _MOMENTS if values.get(name)
    }
    return WebNameReport(**(values | moments))


def read_web_name(session: Session) -> StoredWebName | None:
    row = session.get(WebNameRow, 1)
    if row is None:
        return None
    status = session.get(WebNameStatusRow, 1)
    return StoredWebName(
        row.revision,
        row.label,
        row.removing_since is not None,
        row.sign_in_revision,
        row.sign_in_at.astimezone(UTC) if row.sign_in_at is not None else None,
        row.sign_in_epoch,
        _read(status.report) if status is not None else None,
        status.reported_at.astimezone(UTC) if status is not None else None,
    )


class PostgresWebNameRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    # The app

    def web_name(self) -> StoredWebName | None:
        with self._database.session("REPEATABLE READ") as session:
            return read_web_name(session)

    def label_used(self, label: str) -> bool:
        """Say whether a radio has the name, which Tailscale could give only once."""
        with self._database.session() as session:
            return _label_used(session, label)

    def save(self, revision: int, label: str, sign_in: bool, actor: str, request_key: str) -> None:
        """Add or change the name. Only `sign_in` lets the publisher ask Tailscale for a link."""

        def apply(session: Session, now: datetime) -> tuple[str, str]:
            state = session.get_one(RuntimeState, 1)
            if state.fixture_mode:
                raise WebNameError("fixture_source_active")
            row = _locked(session, revision)
            if row is None:
                row = WebNameRow(id=1, revision=0, label=label)
                session.add(row)
            if _label_used(session, label):
                raise WebNameError("web_name_used")
            renamed = row.label != label
            row.label, row.revision = label, row.revision + 1
            if sign_in:
                row.sign_in_revision, row.sign_in_at = row.revision, now
                row.sign_in_epoch = str(state.epoch)
            session.flush()
            session.execute(
                update(PublicationRow)
                .where(*_PHONE_PORT, PublicationRow.label != label)
                .values(label=label, revision=PublicationRow.revision + 1)
            )
            _forget(session, "waiting_for_approval" if sign_in else "connecting", now)
            return TARGET, "sign_in" if sign_in else "renamed" if renamed else "saved"

        request = [revision, label, sign_in]
        self._change("web_name.save", actor, request_key, request, apply)

    def remove(self, revision: int, actor: str, request_key: str) -> None:
        """Start the removal. The publisher deletes its identity first, and then the name goes."""

        def apply(session: Session, now: datetime) -> tuple[str, str]:
            row = _locked(session, revision)
            if row is None:
                raise WebNameError("revision_conflict")
            row.removing_since, row.revision = now, row.revision + 1
            # The port of the apps goes with the name.
            session.execute(
                update(PublicationRow)
                .where(*_PHONE_PORT)
                .values(retiring_since=now, revision=PublicationRow.revision + 1, updated_at=now)
            )
            _forget(session, "connecting", now)
            return TARGET, "removing"

        self._change("web_name.remove", actor, request_key, [revision], apply)

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[Session, datetime], tuple[str, str]],
    ) -> None:
        # The lock of the other names, because no two may be the same.
        change_once(
            self._database,
            self._clock,
            PUBLICATION_LOCK,
            action,
            actor,
            request_key,
            request,
            apply,
        )

    # The connectors

    def wanted(self) -> StoredWebName | None:
        with self._database.session("REPEATABLE READ") as session:
            if session.get_one(RuntimeState, 1).fixture_mode:
                return None
            return read_web_name(session)

    def report(self, revision: int, report: WebNameReport, at: datetime) -> None:
        with self._database.session() as session:
            # The lock keeps the row while the report refers to it.
            known = select(WebNameRow.id).where(WebNameRow.id == 1, WebNameRow.revision == revision)
            if session.scalar(known.with_for_update(key_share=True)) is None:
                return
            _report(session, report, at)

    def finish(self, revision: int, epoch: str) -> None:
        """Forget a name whose identity the publisher deleted."""
        with self._database.session() as session:
            row = session.get(WebNameRow, 1, with_for_update=True)
            if row is None or row.removing_since is None or row.revision != revision:
                return
            if str(session.get_one(RuntimeState, 1).epoch) != epoch:
                return
            record_audit(session, self._clock(), KEEPER, "web_name.finish", TARGET, "removed")
            session.delete(row)


def _report(session: Session, report: WebNameReport, at: datetime) -> None:
    values = {"report": _stored(report), "reported_at": at}
    session.execute(
        insert(WebNameStatusRow)
        .values(id=1, **values)
        .on_conflict_do_update(index_elements=["id"], set_=values)
    )


def _forget(session: Session, state: str, at: datetime) -> None:
    """Drop what was true before a change, such as a link, until the publisher answers it."""
    status = session.get(WebNameStatusRow, 1)
    fresh = status is None or _read(status.report).fresh
    _report(session, WebNameReport(state, fresh=fresh), at)


def _locked(session: Session, revision: int) -> WebNameRow | None:
    row = session.get(WebNameRow, 1, with_for_update=True)
    if (row.revision if row is not None else 0) != revision:
        raise WebNameError("revision_conflict")
    if row is not None and row.removing_since is not None:
        raise WebNameError("web_name_removing")
    return row


def _label_used(session: Session, label: str) -> bool:
    used = select(PublicationRow.id).where(PublicationRow.label == label, ~and_(*_PHONE_PORT))
    return session.scalar(used) is not None
