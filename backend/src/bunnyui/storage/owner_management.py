"""A local-owner operation has a protected receipt in the source's existing command queue."""

from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid7

from bunnyui.domain.auth import AuthError, digest
from bunnyui.domain.commands import IN_FLIGHT_STATES
from bunnyui.domain.observations import NodeNotFound, utc_now
from bunnyui.domain.owner_management import (
    OWNER_OPERATIONS,
    QUALIFIED_OWNER_RADIOS,
    OwnerAction,
    OwnerEnd,
    OwnerEnrollment,
    OwnerJob,
    OwnerManagement,
    OwnerOperation,
    OwnerPreview,
    OwnerProfile,
    OwnerQualification,
    OwnerSnapshot,
    OwnerStage,
)
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.radio_names import valid_owner_name
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.command_tables import CommandRow, OwnerEnrollmentRow
from bunnyui.storage.command_transactions import lock_radio
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_enrollment import Local, binding
from bunnyui.storage.owner_operations import (
    ACTIVE,
    DEADLINE,
    SNAPSHOT_LIFE,
    WRITE_POSSIBLE,
    effective,
    expiration,
    lookup,
    loss,
    operation,
    owns_writer,
    permitted,
    snapshot,
)
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.sources import release_request
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session


def _key(actor: str, value: str) -> str:
    return "owner:" + digest(actor + ":" + value)


def _state(session: Session, *, exclusive: bool = False) -> RuntimeState:
    return session.scalars(
        select(RuntimeState).where(RuntimeState.id == 1).with_for_update(read=not exclusive)
    ).one()


def _audit(session: Session, actor: str, result: str, id: str, now: datetime) -> None:
    session.add(
        AuditRow(
            id=str(uuid7()),
            occurred_at=now,
            actor_id=actor,
            action="radio.owner",
            target_id=id,
            result=result,
        )
    )


def _same(row: CommandRow, local: Local, state: RuntimeState) -> bool:
    return (
        row.epoch == state.epoch
        and row.source_id == local.profile.source_id
        and row.request.get("enrollment_revision") == local.enrollment_revision
        and row.request["generation"] == local.generation
        and row.request["source_revision"] == local.config_revision
        and row.request["firmware"] == local.profile.firmware
        and row.request["profile"] == local.fingerprint
        and row.request["board"] == local.profile.board
    )


def _latest(session: Session, target: str, *filters: ColumnElement[bool]) -> CommandRow | None:
    query = select(CommandRow).where(
        CommandRow.operation.in_(OWNER_OPERATIONS), CommandRow.target_id == target, *filters
    )
    return session.scalar(query.order_by(CommandRow.sequence.desc()).limit(1))


def _snapshot(
    session: Session, target: str, local: Local, state: RuntimeState
) -> OwnerSnapshot | None:
    # Only a queued operation can be canceled, so it could never change the prior read.
    row = _latest(session, target, CommandRow.state != "owner_canceled")
    return snapshot(row) if row is not None and _same(row, local, state) else None


class PostgresOwnerManagement:
    def __init__(
        self,
        database: Database,
        qualified: frozenset[OwnerQualification] = QUALIFIED_OWNER_RADIOS,
    ) -> None:
        self._database = database
        self._qualified = qualified

    def enrollment(self, target: str) -> OwnerEnrollment:
        with self._database.session("REPEATABLE READ") as session:
            return binding(session, target, self._qualified, session.get_one(RuntimeState, 1)).view

    def set_enrollment(
        self, actor: str, key: str, target: str, revision: str, enabled: bool
    ) -> OwnerEnrollment:
        scoped = "enroll:" + _key(actor, key)
        fingerprint = selection_fingerprint([target, revision, enabled])
        with self._database.session() as session:
            prior = lookup_request(
                session, scoped, fingerprint, expire=release_request, clock=utc_now
            )
            # All owner submissions, claims, and advances hold a shared lock on
            # this row. A grant change serializes with them, including its first insert.
            state = _state(session, exclusive=True)
            if not permitted(session, actor):
                raise AuthError("permission_denied", 403)
            current = binding(session, target, self._qualified, state)
            view = current.view
            if prior is not None:
                return view
            if revision != view.revision:
                raise AuthError("owner_enrollment_conflict", 409)
            now = utc_now()
            if enabled != view.enrolled:
                row = current.row
                if enabled:
                    if current.refusal is not None:
                        raise current.refusal
                    if current.candidate is None or view.source_name is None:
                        raise AuthError("owner_profile_unqualified", 409)
                    if row is None:
                        row = OwnerEnrollmentRow(target_id=target)
                        session.add(row)
                    row.profile = current.candidate.fingerprint
                    row.source_revision = current.candidate.config_revision
                    row.source_id = current.candidate.profile.source_id
                    row.source_name = view.source_name
                else:
                    for pending in session.scalars(
                        select(CommandRow)
                        .where(
                            CommandRow.target_id == target,
                            CommandRow.operation.in_(OWNER_OPERATIONS),
                            CommandRow.state.in_(ACTIVE),
                        )
                        .order_by(CommandRow.sequence)
                        .with_for_update()
                    ):
                        status, code = effective(pending, state, now)
                        if status in ACTIVE:
                            loss(pending, "owner_enrollment_revoked", now)
                        else:
                            pending.state, pending.reason, pending.changed_at = status, code, now
                        _audit(session, pending.actor_id, pending.state, pending.id, now)
                assert row is not None
                row.epoch, row.revision, row.enabled = state.epoch, uuid7(), enabled
                _audit(session, actor, "enrolled" if enabled else "revoked", target, now)
                session.flush()
            remember_request(session, scoped, fingerprint, {"target_id": target}, now)
            return binding(session, target, self._qualified, state).view

    def management(self, target: str, actor: str) -> OwnerManagement:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get_one(RuntimeState, 1)
            current = binding(session, target, self._qualified, state)
            view = current.view
            reason = view.reason or (None if view.enrolled else "owner_enrollment_required")
            local = current.granted
            saved = _snapshot(session, target, local, state) if local is not None else None
            latest = _latest(session, target, CommandRow.actor_id == actor)
            return OwnerManagement(
                target,
                view.source_id,
                view.source_name,
                reason is None,
                reason,
                saved,
                latest.id if latest else None,
            )

    def _require_binding(
        self, session: Session, target: str, source: str, state: RuntimeState
    ) -> Local:
        local = binding(session, target, self._qualified, state).authorized()
        if local.profile.source_id != source:
            raise AuthError("owner_connection_unavailable", 409)
        return local

    def _read_for_edit(
        self,
        session: Session,
        state: RuntimeState,
        target: str,
        local: Local,
        revision: str,
        name: str,
        now: datetime,
    ) -> OwnerSnapshot:
        if not valid_owner_name(name):
            raise AuthError("invalid_owner_name", 422)
        saved = _snapshot(session, target, local, state)
        if saved is None or not saved.read_at <= now < saved.read_at + SNAPSHOT_LIFE:
            raise AuthError("owner_read_required", 409)
        if saved.rename_blocked_reason is not None:
            raise AuthError("owner_name_read_only", 409)
        if revision != saved.revision:
            raise AuthError("owner_revision_conflict", 409)
        if name == saved.long_name:
            raise AuthError("owner_name_unchanged", 422)
        return saved

    def preview(self, target: str, source: str, revision: str, name: str) -> OwnerPreview:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get_one(RuntimeState, 1)
            local = self._require_binding(session, target, source, state)
            saved = self._read_for_edit(session, state, target, local, revision, name, utc_now())
            return OwnerPreview(target, source, revision, saved.long_name, name)

    def submit(
        self,
        actor: str,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None,
        name: str | None,
    ) -> OwnerOperation:
        scoped = _key(actor, key)
        fingerprint = selection_fingerprint([target, source, action, revision, name])
        with self._database.session() as session:
            lookup_request(session, scoped, fingerprint, expire=release_request, clock=utc_now)
            prior = session.scalar(select(CommandRow).where(CommandRow.request_key == scoped))
            state = _state(session)
            if prior is not None:
                if prior.fingerprint != fingerprint:
                    raise AuthError("idempotency_conflict", 409)
                return operation(prior, state, utc_now())
            local = self._require_binding(session, target, source, state)
            if not permitted(session, actor):
                raise AuthError("permission_denied", 403)
            lock_radio(session, local.profile.native_id)
            now = utc_now()
            latest = _latest(session, target)
            if latest is not None and effective(latest, state, now)[0] in ACTIVE:
                raise AuthError("owner_operation_pending", 409)
            expires = now + DEADLINE
            if action == "rename":
                saved = self._read_for_edit(
                    session, state, target, local, revision or "", name or "", now
                )
                expires = min(expires, saved.read_at + SNAPSHOT_LIFE)
            # Local changes consume the one radio owner as well as the HTTP rate limit.
            recent = (
                select(CommandRow.id)
                .where(
                    CommandRow.operation.in_(OWNER_OPERATIONS),
                    CommandRow.source_id == source,
                    CommandRow.changed_at >= now - timedelta(minutes=1),
                )
                .limit(6)
                .subquery()
            )
            if session.scalar(select(func.count()).select_from(recent)) == 6:
                raise AuthError("owner_rate_limited", 429, retry_after=60)
            id = str(uuid7())
            row = CommandRow(
                id=id,
                epoch=state.epoch,
                request_key=scoped,
                fingerprint=fingerprint,
                actor_id=actor,
                source_id=source,
                network_id=local.profile.network_id,
                physical_id=local.profile.native_id,
                target_id=target,
                operation="owner_" + action,
                state="owner_queued",
                changed_at=now,
                request={
                    "generation": local.generation,
                    "source_revision": local.config_revision,
                    "profile": local.fingerprint,
                    "enrollment_revision": local.enrollment_revision,
                    "board": local.profile.board,
                    "firmware": local.profile.firmware,
                    "revision": revision,
                    "long_name": name,
                    "created_at": now.isoformat(),
                    "expires_at": expires.isoformat(),
                },
                evidence=[],
                outcome_seen=True,
            )
            session.add(row)
            remember_request(session, scoped, fingerprint, {"command_id": id}, now)
            _audit(session, actor, "queued", id, now)
            return operation(row, state, now)

    def receipt(self, actor: str, id: str) -> OwnerOperation:
        with self._database.session() as session:
            row = lookup(session, id)
            if row.actor_id != actor:
                raise AuthError("owner_operation_not_found", 404)
            return operation(row, session.get_one(RuntimeState, 1), utc_now())

    def by_key(self, actor: str, target: str, key: str) -> OwnerOperation:
        with self._database.session() as session:
            row = session.scalar(
                select(CommandRow).where(CommandRow.request_key == _key(actor, key))
            )
            if row is None or row.target_id != target:
                raise AuthError("owner_operation_not_found", 404)
            return operation(row, session.get_one(RuntimeState, 1), utc_now())

    def cancel(self, actor: str, id: str, key: str) -> OwnerOperation:
        scoped = "cancel:" + _key(actor, key)
        fingerprint = selection_fingerprint(id)
        with self._database.session() as session:
            prior = lookup_request(
                session, scoped, fingerprint, expire=release_request, clock=utc_now
            )
            state = _state(session)
            row = lookup(session, id, lock=True)
            now = utc_now()
            if row.actor_id != actor:
                raise AuthError("owner_operation_not_found", 404)
            if prior is None:
                if effective(row, state, now)[0] != "owner_queued":
                    raise AuthError("owner_operation_started", 409)
                row.state, row.changed_at = "owner_canceled", now
                remember_request(session, scoped, fingerprint, {"command_id": id}, now)
                _audit(session, actor, "canceled", id, now)
            return operation(row, state, now)

    def _admit(
        self,
        session: Session,
        row: CommandRow,
        profile: OwnerProfile,
        generation: int,
        epoch: str,
        state: RuntimeState,
        now: datetime,
    ) -> bool:
        # A departed process cannot alter a replacement's job, even by rejecting it.
        if (
            row.state not in ACTIVE
            or str(row.epoch) != epoch
            or row.request["generation"] != generation
            or row.request["profile"] != selection_fingerprint(asdict(profile))
        ):
            return False
        reason: str | None = None
        if str(state.epoch) != epoch or row.epoch != state.epoch:
            reason = "installation_restored"
        elif now >= expiration(row):
            reason = "owner_operation_expired"
        elif not permitted(session, row.actor_id):
            reason = "permission_denied"
        else:
            try:
                local = self._require_binding(session, row.target_id, profile.source_id, state)
                if row.request.get("enrollment_revision") != local.enrollment_revision:
                    reason = "owner_enrollment_revoked"
                elif (
                    local.profile != profile
                    or local.generation != generation
                    or not _same(row, local, state)
                ):
                    reason = "owner_connection_unavailable"
            except AuthError as error:
                reason = error.code
            except NodeNotFound:
                reason = "owner_connection_unavailable"
        if reason:
            loss(row, reason, now)
            _audit(session, row.actor_id, row.state, row.id, now)
        return reason is None

    def claim(self, profile: OwnerProfile, generation: int, epoch: str) -> OwnerJob | None:
        if profile.qualification not in self._qualified:
            return None
        with self._database.session() as session:
            state = _state(session)
            lock_radio(session, profile.native_id)
            in_flight = session.scalar(
                select(CommandRow.id)
                .where(
                    CommandRow.physical_id == profile.native_id,
                    CommandRow.state.in_(IN_FLIGHT_STATES),
                )
                .limit(1)
            )
            if in_flight is not None or owns_writer(session, profile.native_id, state, utc_now()):
                return None
            row = session.scalar(
                select(CommandRow)
                .where(
                    CommandRow.operation.in_(OWNER_OPERATIONS),
                    CommandRow.source_id == profile.source_id,
                    CommandRow.state == "owner_queued",
                    CommandRow.epoch == state.epoch,
                    CommandRow.request["generation"].astext == str(generation),
                    CommandRow.request["profile"].astext == selection_fingerprint(asdict(profile)),
                )
                .order_by(CommandRow.sequence)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if row is None or not self._admit(
                session, row, profile, generation, epoch, state, utc_now()
            ):
                return None
            row.state, row.changed_at = "owner_reading", utc_now()
            return OwnerJob(
                row.id,
                "rename" if row.operation == "owner_rename" else "read",
                row.request["enrollment_revision"],
                row.request["revision"],
                row.request["long_name"],
            )

    def advance(
        self, job_id: str, profile: OwnerProfile, generation: int, epoch: str, stage: OwnerStage
    ) -> bool:
        with self._database.session() as session:
            state = _state(session)
            row = lookup(session, job_id, lock=True)
            now = utc_now()
            if not self._admit(session, row, profile, generation, epoch, state, now):
                return False
            transitions = {
                "reading": "owner_reading",
                "writing": "owner_reading",
                "checking": "owner_writing",
            }
            if row.state != transitions[stage] or (
                stage != "reading" and row.operation != "owner_rename"
            ):
                return False
            row.state, row.changed_at = "owner_" + stage, now
            return True

    def finish(
        self,
        job_id: str,
        profile: OwnerProfile,
        generation: int,
        epoch: str,
        state: OwnerEnd,
        code: str | None,
        long_name: str | None,
        revision: str | None,
    ) -> None:
        with self._database.session() as session:
            installation = _state(session)
            row = lookup(session, job_id, lock=True)
            now = utc_now()
            if not self._admit(session, row, profile, generation, epoch, installation, now):
                return
            if state == "verified" and (
                row.state
                != ("owner_reading" if row.operation == "owner_read" else "owner_checking")
                or long_name is None
                or revision is None
                or (row.operation == "owner_rename" and row.request["long_name"] != long_name)
            ):
                state, code = "unknown", "owner_outcome_unknown"
            if (
                state == "rejected"
                and row.state in WRITE_POSSIBLE
                and code != "owner_readback_mismatch"
            ):
                state = "unknown"
            row.state, row.reason, row.changed_at = "owner_" + state, code, now
            if (
                (
                    state == "verified"
                    or (
                        state == "rejected"
                        and code
                        in {"owner_changed", "owner_readback_mismatch", "owner_name_read_only"}
                    )
                )
                and long_name is not None
                and revision is not None
            ):
                row.evidence = [
                    {
                        "long_name": long_name,
                        "revision": revision,
                        "read_at": now.isoformat(),
                        "rename_blocked_reason": "owner_name_read_only"
                        if code == "owner_name_read_only"
                        else None,
                    }
                ]
            _audit(session, row.actor_id, row.state, row.id, now)
