"""Store names on the tailnet, and the reports of the processes that serve them."""

from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid7

from bunnyui.domain.observations import utc_now
from bunnyui.domain.publications import (
    MAX_PUBLICATIONS,
    AccessKey,
    Binding,
    Publication,
    PublicationError,
    PublicationStatus,
)
from bunnyui.domain.secrets import SealedSecret
from bunnyui.ports.publications import (
    PortReport,
    PublicationPlan,
    SealedAccessKey,
    TailnetReport,
)
from bunnyui.storage.audited_changes import change_once, record_audit
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.publication_tables import (
    PublicationRow,
    PublicationStatusRow,
    TailscaleAccessRow,
)
from bunnyui.storage.source_tables import SourceConfigurationRow
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui.storage.web_name_tables import WebNameRow, WebNameStatusRow
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, undefer

# Serializes the limit on names, and the rule that a virtual node has one name or two.
PUBLICATION_LOCK = 478033288747
KEEPER = "publication-keeper"


def _utc(value: datetime | None) -> datetime | None:
    return value.astimezone(UTC) if value is not None else None


def _state(session: Session) -> RuntimeState:
    state = session.get(RuntimeState, 1)
    if state is None:
        raise PublicationError("runtime_state_unavailable", 503)
    return state


def _binding(session: Session, node: VirtualNodeRow) -> Binding:
    """Return the radio identity that the virtual node presents now."""
    source = session.get(SourceConfigurationRow, node.source_id)
    if source is None:
        raise PublicationError("source_not_found", 404)
    return Binding(
        node.source_id, str(source.settings["expected_node_id"]).lower(), node.target_node_id
    )


def _bind(row: PublicationRow, binding: Binding) -> None:
    row.source_id = binding.source_id
    row.radio_node_id = binding.radio_node_id
    row.target_node_id = binding.target_node_id


def _web_account(session: Session) -> str | None:
    """Return who approved the name of the web page, as far as the publisher knows at present."""
    return session.scalar(select(WebNameStatusRow.report["account"].astext))


def _account_changed(row: PublicationRow, account: str | None) -> bool:
    return row.web_account is not None and account not in {None, row.web_account}


def _status(row: PublicationStatusRow | None, served: bool) -> PublicationStatus:
    if row is None or row.tailnet is None or row.tailnet_at is None:
        return PublicationStatus()
    # Without an enabled virtual node, nothing reports the port, and it is certainly closed.
    tailnet, port = row.tailnet, (row.port or {}) if served else {}
    # The older report decides, because the state needs both.
    late = row.port_at if served and row.port_at is not None else row.tailnet_at
    observed = min(row.tailnet_at, late)
    return PublicationStatus(
        tailnet=tailnet["state"],
        code=tailnet["code"],
        full_name=tailnet["full_name"],
        port_open=tailnet["listening"] and port.get("accepting", False),
        sessions=port.get("sessions", 0),
        observed_at=_utc(observed),
    )


def _view(
    row: PublicationRow,
    status: PublicationStatusRow | None,
    present: Binding,
    served: bool,
    account: str | None,
) -> Publication:
    other = _account_changed(row, account)
    binding = Binding(row.source_id, row.radio_node_id, row.target_node_id)
    return Publication(
        row.id,
        row.revision,
        row.virtual_node_id,
        row.label,
        row.wanted,
        binding,
        row.replaces_id,
        _utc(row.retiring_since),
        row.device_id,
        _utc(row.last_app_at),
        binding != present or other,
        account if other else row.web_account,
        status=_status(status, served),
    )


def read_publications(session: Session) -> tuple[Publication, ...]:
    rows = session.execute(
        select(PublicationRow, PublicationStatusRow, VirtualNodeRow)
        .join(VirtualNodeRow, VirtualNodeRow.id == PublicationRow.virtual_node_id)
        .outerjoin(PublicationStatusRow, PublicationStatusRow.id == PublicationRow.id)
        .order_by(PublicationRow.label)
    ).all()
    account = (
        _web_account(session) if any(row.web_account is not None for row, _, _ in rows) else None
    )
    return tuple(
        _view(row, status, _binding(session, node), node.enabled, account)
        for row, status, node in rows
    )


def _access(row: TailscaleAccessRow | None) -> AccessKey:
    if row is None:
        return AccessKey()
    return AccessKey(
        row.secret_key_id is not None,
        row.revision,
        row.state,
        _utc(row.expires_at),
        _utc(row.checked_at),
    )


class PostgresPublicationRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def _change(
        self,
        action: str,
        actor: str,
        request_key: str,
        request: object,
        apply: Callable[[Session, datetime], tuple[str, str]],
    ) -> str:
        return change_once(
            self._database,
            self._clock,
            PUBLICATION_LOCK,
            action,
            actor,
            request_key,
            request,
            apply,
        )

    # The app

    def publications(self) -> tuple[Publication, ...]:
        with self._database.session("REPEATABLE READ") as session:
            return read_publications(session)

    def publication(self, publication_id: str) -> Publication:
        found = next((item for item in self.publications() if item.id == publication_id), None)
        if found is None:
            raise PublicationError("publication_not_found", 404)
        return found

    @staticmethod
    def _locked(session: Session, publication_id: str, revision: int) -> PublicationRow:
        row = session.get(PublicationRow, publication_id, with_for_update=True)
        if row is None:
            raise PublicationError("publication_not_found", 404)
        if row.revision != revision:
            raise PublicationError("revision_conflict", 409)
        if row.retiring_since is not None:
            raise PublicationError("publication_retiring", 409)
        return row

    @staticmethod
    def _node(session: Session, node_id: str) -> VirtualNodeRow:
        node = session.get(VirtualNodeRow, node_id, with_for_update={"read": True})
        if node is None:
            raise PublicationError("virtual_node_not_found", 404)
        return node

    def create(
        self,
        virtual_node_id: str,
        label: str | None,
        replaces_id: str | None,
        actor: str,
        request_key: str,
        web_account: str | None = None,
    ) -> Publication:
        def change(session: Session, now: datetime) -> tuple[str, str]:
            if _state(session).fixture_mode:
                raise PublicationError("fixture_source_active", 409)
            node = self._node(session, virtual_node_id)
            count = session.scalar(select(func.count()).select_from(PublicationRow)) or 0
            if count >= MAX_PUBLICATIONS:
                raise PublicationError("publication_limit", 409)
            web = session.get(WebNameRow, 1)
            used = set(session.scalars(select(PublicationRow.label)))
            if web_account is None:
                name = label
                used |= {web.label} if web is not None else set()
            elif web is None or web.removing_since or _web_account(session) != web_account:
                raise PublicationError("web_name_changed", 409)
            else:
                name = web.label
            if name is None:
                raise PublicationError("invalid_publication_label")
            if name in used:
                raise PublicationError("publication_label_used", 409)
            present = list(
                session.scalars(
                    select(PublicationRow.id).where(
                        PublicationRow.virtual_node_id == virtual_node_id,
                        PublicationRow.retiring_since.is_(None),
                    )
                )
            )
            if len(present) > 1:
                raise PublicationError("name_change_in_progress", 409)
            if present != ([replaces_id] if replaces_id is not None else []):
                raise PublicationError(
                    "virtual_node_already_published" if present else "publication_not_found", 409
                )
            row = PublicationRow(
                id=str(uuid7()),
                revision=1,
                virtual_node_id=virtual_node_id,
                label=name,
                web_account=web_account,
                wanted=True,
                replaces_id=replaces_id,
                created_at=now,
                updated_at=now,
            )
            _bind(row, _binding(session, node))
            session.add(row)
            return row.id, "replacing" if replaces_id is not None else "created"

        request = [virtual_node_id, label, replaces_id]
        if web_account is not None:
            request.append(web_account)
        return self.publication(
            self._change("publication.create", actor, request_key, request, change)
        )

    def save(
        self,
        publication_id: str,
        revision: int,
        wanted: bool,
        accept_binding: bool,
        actor: str,
        request_key: str,
    ) -> Publication:
        """Turn a name on or off. A new revision also makes the publisher try again."""

        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = self._locked(session, publication_id, revision)
            present = _binding(session, self._node(session, row.virtual_node_id))
            account = _web_account(session) if row.web_account is not None else None
            other = _account_changed(row, account)
            bound = Binding(row.source_id, row.radio_node_id, row.target_node_id)
            changed = other or present != bound
            if wanted and changed and not accept_binding:
                raise PublicationError("binding_review_required", 409)
            if accept_binding:
                _bind(row, present)
                row.web_account = account if other else row.web_account
            row.wanted, row.revision, row.updated_at = wanted, row.revision + 1, now
            result = "on" if wanted else "off"
            return row.id, f"{result}_rebound" if accept_binding and changed else result

        request = [publication_id, revision, wanted, accept_binding]
        self._change("publication.save", actor, request_key, request, change)
        return self.publication(publication_id)

    def retire(
        self,
        publication_id: str,
        revision: int,
        accept_unproven: bool,
        actor: str,
        request_key: str,
    ) -> None:
        """Start the removal. The keeper finishes it after the connected apps have left."""

        def change(session: Session, now: datetime) -> tuple[str, str]:
            row = self._locked(session, publication_id, revision)
            counterpart = session.scalar(
                select(PublicationRow.id).where(
                    PublicationRow.virtual_node_id == row.virtual_node_id,
                    PublicationRow.id != row.id,
                    PublicationRow.retiring_since.is_not(None),
                )
            )
            if counterpart is not None:
                # Another administrator can have decided the other way about the same two names.
                raise PublicationError("other_name_retiring", 409)
            successor = session.scalar(
                select(PublicationRow).where(
                    PublicationRow.replaces_id == publication_id,
                    PublicationRow.retiring_since.is_(None),
                )
            )
            unproven = successor is not None and successor.last_app_at is None
            if unproven and not accept_unproven:
                raise PublicationError("replacement_unproven", 409)
            row.retiring_since, row.revision, row.updated_at = now, row.revision + 1, now
            return row.id, "retiring_unproven" if unproven else "retiring"

        request = [publication_id, revision, accept_unproven]
        self._change("publication.retire", actor, request_key, request, change)

    def access_key(self) -> AccessKey:
        with self._database.session("REPEATABLE READ") as session:
            return _access(session.get(TailscaleAccessRow, 1))

    def store_access_key(
        self, secret: SealedSecret | None, fingerprint: str, revision: int, actor: str, key: str
    ) -> AccessKey:
        """Replace the sealed key, or delete it. The request record holds only its fingerprint."""

        def change(session: Session, _now: datetime) -> tuple[str, str]:
            row = session.get(TailscaleAccessRow, 1)
            if (row.revision if row is not None else 0) != revision:
                raise PublicationError("revision_conflict", 409)
            if row is None:
                row = TailscaleAccessRow(id=1)
                session.add(row)
            row.revision = revision + 1
            row.secret_key_id = secret.key_id if secret is not None else None
            row.secret_ciphertext = secret.ciphertext if secret is not None else None
            row.state = "unchecked" if secret is not None else "missing"
            row.expires_at = row.checked_at = None
            return "tailscale", "stored" if secret is not None else "deleted"

        self._change("tailscale_key.save", actor, key, [fingerprint, revision], change)
        return self.access_key()

    # The connectors

    def plan(self) -> PublicationPlan:
        with self._database.session("REPEATABLE READ") as session:
            state = _state(session)
            if state.fixture_mode:
                return PublicationPlan(str(state.epoch), ())
            revisions = session.execute(
                select(
                    PublicationRow.id, PublicationRow.device_revision, PublicationRow.key_revision
                )
            ).all()
            return PublicationPlan(
                str(state.epoch),
                read_publications(session),
                {row.id: row.device_revision for row in revisions if row.device_revision},
                frozenset(
                    row.id
                    for row in revisions
                    if row.key_revision and row.key_revision > (row.device_revision or 0)
                ),
            )

    def _report(self, column: str, values: dict[str, dict[str, object]], at: datetime) -> None:
        with self._database.session() as session:
            if column == "port":
                # The single session service reports its entire roster. An empty roster
                # from its keeper also closes every port left open by a crash.
                session.execute(
                    update(PublicationStatusRow)
                    .where(
                        PublicationStatusRow.id.not_in(tuple(values)),
                        PublicationStatusRow.port.is_not(None),
                    )
                    .values(port=None, port_at=None)
                )
            known = set(
                session.scalars(select(PublicationRow.id).where(PublicationRow.id.in_(values)))
            )
            for id in sorted(known):
                report = {column: values[id], f"{column}_at": at}
                session.execute(
                    insert(PublicationStatusRow)
                    .values(id=id, **report)
                    .on_conflict_do_update(index_elements=["id"], set_=report)
                )

    def report_tailnet(self, reports: dict[str, TailnetReport], at: datetime) -> None:
        self._report("tailnet", {id: asdict(item) for id, item in reports.items()}, at)

    def report_ports(self, reports: dict[str, PortReport], at: datetime) -> None:
        self._report(
            "port",
            {
                id: {"accepting": item.accepting, "sessions": item.sessions}
                for id, item in reports.items()
            },
            at,
        )
        proven = {id: item.last_app_at for id, item in reports.items() if item.last_app_at}
        if not proven:
            return
        with self._database.session() as session:
            rows = session.scalars(
                select(PublicationRow)
                .where(PublicationRow.id.in_(proven))
                .order_by(PublicationRow.id)
                .with_for_update()
            )
            for row in rows:
                row.last_app_at = max(proven[row.id], row.last_app_at or proven[row.id])

    def sealed_access_key(self) -> SealedAccessKey:
        with self._database.session("REPEATABLE READ") as session:
            row = session.get(
                TailscaleAccessRow, 1, options=[undefer(TailscaleAccessRow.secret_ciphertext)]
            )
            if row is None or row.secret_key_id is None or row.secret_ciphertext is None:
                return SealedAccessKey(row.revision if row is not None else 0, "missing")
            return SealedAccessKey(
                row.revision,
                row.state,
                SealedSecret(row.secret_key_id, row.secret_ciphertext),
                _utc(row.expires_at),
                _utc(row.checked_at),
            )

    def report_access_key(
        self, revision: int, state: str, expires_at: datetime | None, at: datetime
    ) -> None:
        with self._database.session() as session:
            row = session.get(TailscaleAccessRow, 1, with_for_update=True)
            # A key that was replaced during the check keeps its own state.
            if row is not None and row.revision == revision and row.secret_key_id is not None:
                row.state, row.expires_at, row.checked_at = state, expires_at, at

    def record_key(self, publication_id: str, revision: int) -> None:
        """Remember that a one-time key exists, before anyone can use it."""
        with self._database.session() as session:
            row = session.get(PublicationRow, publication_id, with_for_update=True)
            gone = row is None or row.revision != revision or row.retiring_since is not None
            # The name of the web page belongs to a person, and no key may ever replace it.
            if row is None or gone or row.web_account is not None:
                raise PublicationError("revision_conflict", 409)
            row.key_revision = revision

    def record_device(self, publication_id: str, device_id: str, revision: int) -> None:
        """Remember the device that joined with a one-time key of this publication.

        A device that no key explains is not ours, whatever the publisher says about it. A later
        deletion must never reach it.
        """
        with self._database.session() as session:
            row = session.get(PublicationRow, publication_id, with_for_update=True)
            if row is None:
                return
            if row.device_id != device_id:
                if not row.key_revision or row.key_revision <= (row.device_revision or 0):
                    return
                now = self._clock()
                record_audit(session, now, KEEPER, "publication.device", row.id, "added")
            row.device_id, row.device_revision = device_id, revision

    def finish(self, publication_id: str, result: str, epoch: str, device_id: str | None) -> bool:
        """Forget a retired name, unless its device or the database changed in the meantime."""
        with self._database.session() as session:
            row = session.get(PublicationRow, publication_id, with_for_update=True)
            if row is None or row.retiring_since is None or row.device_id != device_id:
                return False
            if str(_state(session).epoch) != epoch:
                return False
            record_audit(session, self._clock(), KEEPER, "publication.finish", row.id, result)
            session.delete(row)
            return True
