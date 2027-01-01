"""A local settings operation has a protected receipt in the source's existing command queue."""

from dataclasses import asdict
from datetime import datetime, timedelta
from uuid import uuid7

from bunnyui.domain.auth import AuthError, digest
from bunnyui.domain.command_pacing import RADIO_INTERVAL
from bunnyui.domain.commands import IN_FLIGHT_STATES
from bunnyui.domain.display_timeouts import same_display_timeout
from bunnyui.domain.observations import NodeNotFound, utc_now
from bunnyui.domain.owner_management import (
    OWNER_CHANGES,
    OWNER_OPERATIONS,
    RESTARTING_SETTINGS,
    SETTING_ACTIONS,
    TESTED_RADIOS,
    OwnerAction,
    OwnerEnd,
    OwnerEnrollment,
    OwnerJob,
    OwnerManagement,
    OwnerOperation,
    OwnerProfile,
    OwnerStage,
    RadioSetting,
    RemoteTarget,
    SettingManagement,
    SettingPreview,
    SettingReading,
    SettingSummary,
    TestedRadios,
)
from bunnyui.domain.pages import selection_fingerprint
from bunnyui.domain.setting_forms import (
    READ_ONLY,
    confirmation,
    explain,
    form,
    is_meshcore,
    refusal,
    value_text,
)
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.command_tables import CommandRow, OwnerEnrollmentRow
from bunnyui.storage.command_transactions import lock_radio
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.owner_enrollment import Binding, Local, binding
from bunnyui.storage.owner_operations import (
    ACTIVE,
    DEADLINE,
    REMOTE_DEADLINE,
    RESTART_DELAY,
    RESTARTING,
    SETTINGS,
    SNAPSHOT_LIFE,
    WRITE_POSSIBLE,
    effective,
    expiration,
    generation,
    lookup,
    loss,
    operation,
    owns_writer,
    permitted,
    reading,
    saved_value,
    snapshot,
)
from bunnyui.storage.request_keys import lookup_request, remember_request
from bunnyui.storage.sources import release_request
from sqlalchemy import BigInteger, ColumnElement, cast, func, select
from sqlalchemy.orm import Session


def _operations(setting: RadioSetting) -> tuple[str, ...]:
    return tuple(f"owner_{action}" for action in SETTING_ACTIONS[setting])


def _key(actor: str, value: str) -> str:
    return "owner:" + digest(actor + ":" + value)


def _state(session: Session, *, exclusive: bool = False) -> RuntimeState:
    return session.scalars(
        select(RuntimeState).where(RuntimeState.id == 1).with_for_update(read=not exclusive)
    ).one()


def _reached(setting: RadioSetting, wanted: str | int | None, value: str | int) -> bool:
    if setting == "display" and isinstance(wanted, int) and isinstance(value, int):
        return same_display_timeout(wanted, value)
    return wanted == value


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
        and generation(row) == local.generation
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


def _evidence(
    session: Session, target: str, setting: RadioSetting, local: Local | None, state: RuntimeState
) -> CommandRow | None:
    # Only a queued operation can be canceled, so it could never change the prior read.
    row = _latest(
        session,
        target,
        CommandRow.state != "owner_canceled",
        CommandRow.operation.in_(_operations(setting)),
    )
    return row if row is not None and local is not None and _same(row, local, state) else None


class PostgresOwnerManagement:
    def __init__(self, database: Database, tested: TestedRadios = TESTED_RADIOS) -> None:
        self._database = database
        self._tested = tested

    def _zero(self, setting: RadioSetting, current: Binding) -> int | None:
        """What a saved zero means on this radio's build."""
        if current.candidate is None:
            return None
        return self._tested.get(setting, {}).get(current.candidate.profile.qualification)

    def _bind(
        self, session: Session, target: str, setting: RadioSetting, state: RuntimeState
    ) -> Binding:
        return binding(session, target, setting, self._tested.get(setting, {}), state)

    def enrollment(self, target: str, setting: RadioSetting = "name") -> OwnerEnrollment:
        with self._database.session("REPEATABLE READ") as session:
            return self._bind(session, target, setting, session.get_one(RuntimeState, 1)).view

    def set_enrollment(
        self,
        actor: str,
        key: str,
        target: str,
        revision: str,
        enabled: bool,
        setting: RadioSetting = "name",
    ) -> OwnerEnrollment:
        scoped = "enroll:" + _key(actor, key)
        fingerprint = selection_fingerprint([target, setting, revision, enabled])
        with self._database.session() as session:
            prior = lookup_request(
                session, scoped, fingerprint, expire=release_request, clock=utc_now
            )
            # All owner submissions, claims, and advances hold a shared lock on
            # this row. A grant change serializes with them, including its first insert.
            state = _state(session, exclusive=True)
            if not permitted(session, actor):
                raise AuthError("permission_denied", 403)
            current = self._bind(session, target, setting, state)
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
                        row = OwnerEnrollmentRow(target_id=target, setting=setting)
                        session.add(row)
                    row.profile = current.candidate.grant
                    row.source_revision = current.candidate.config_revision
                    row.source_id = current.candidate.profile.source_id
                    row.source_name = view.source_name
                else:
                    for pending in session.scalars(
                        select(CommandRow)
                        .where(
                            CommandRow.target_id == target,
                            CommandRow.operation.in_(_operations(setting)),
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
            return self._bind(session, target, setting, state).view

    def _summary(
        self,
        session: Session,
        target: str,
        setting: RadioSetting,
        current: Binding,
        state: RuntimeState,
    ) -> SettingSummary:
        saved = reading(
            _evidence(session, target, setting, current.granted, state),
            self._zero(setting, current),
        )
        return SettingSummary(
            setting, saved.text if saved else explain(current.unavailable) or "No saved read"
        )

    def management(self, target: str, actor: str) -> OwnerManagement:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get_one(RuntimeState, 1)
            bound: dict[RadioSetting, Binding] = {
                item: self._bind(session, target, item, state) for item in SETTING_ACTIONS
            }
            current = bound["name"]
            view, reason = current.view, current.unavailable
            latest = _latest(session, target, CommandRow.actor_id == actor)
            return OwnerManagement(
                target,
                view.source_id,
                view.source_name,
                reason is None,
                reason,
                snapshot(_evidence(session, target, "name", current.granted, state)),
                latest.id if latest else None,
                tuple(
                    self._summary(session, target, item, found, state)
                    for item, found in bound.items()
                    if found.view.qualified or found.view.enrolled
                ),
                explain(reason),
            )

    def setting(self, target: str, setting: RadioSetting, actor: str) -> SettingManagement:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get_one(RuntimeState, 1)
            current = self._bind(session, target, setting, state)
            view, reason = current.view, current.unavailable
            latest = _latest(session, target, CommandRow.actor_id == actor)
            zero = self._zero(setting, current)
            saved = reading(_evidence(session, target, setting, current.granted, state), zero)
            return SettingManagement(
                target,
                view.source_id,
                view.source_name,
                reason is None,
                explain(reason),
                saved,
                latest.id if latest else None,
                form(
                    setting,
                    target,
                    saved.value if saved else None,
                    zero,
                    current.candidate.profile.native_id if current.candidate else None,
                ),
            )

    def _require_binding(
        self,
        session: Session,
        target: str,
        source: str,
        setting: RadioSetting,
        state: RuntimeState,
    ) -> Local:
        local = self._bind(session, target, setting, state).authorized()
        if local.profile.source_id != source:
            raise AuthError("owner_connection_unavailable", 409)
        return local

    def _read_for_edit(
        self,
        session: Session,
        state: RuntimeState,
        target: str,
        setting: RadioSetting,
        local: Local,
        revision: str | None,
        value: str | int | None,
        now: datetime,
    ) -> SettingReading:
        if (refused := refusal(setting, target, value)) is not None:
            raise refused
        saved = reading(_evidence(session, target, setting, local, state))
        if saved is None or not saved.read_at <= now < saved.read_at + SNAPSHOT_LIFE:
            raise AuthError("owner_read_required", 409)
        if saved.blocked is not None:
            if setting == "name" and not is_meshcore(target):
                raise AuthError("owner_name_read_only", 409)
            raise AuthError("owner_setting_read_only", 409)
        if revision != saved.revision:
            raise AuthError("owner_revision_conflict", 409)
        if (refused := refusal(setting, target, value, saved.value)) is not None:
            raise refused
        return saved

    def preview(
        self, target: str, setting: RadioSetting, source: str, revision: str, value: str | int
    ) -> SettingPreview:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get_one(RuntimeState, 1)
            local = self._require_binding(session, target, source, setting, state)
            saved = self._read_for_edit(
                session, state, target, setting, local, revision, value, utc_now()
            )
            zero = self._tested[setting][local.profile.qualification]
            return SettingPreview(
                target,
                source,
                revision,
                saved.value,
                value,
                value_text(setting, saved.value, zero),
                value_text(setting, value, zero),
            )

    def submit(
        self,
        actor: str,
        key: str,
        target: str,
        source: str,
        action: OwnerAction,
        revision: str | None = None,
        value: str | int | None = None,
        confirmed: str | None = None,
    ) -> OwnerOperation:
        scoped = _key(actor, key)
        fingerprint = selection_fingerprint([target, source, action, revision, value])
        kind = f"owner_{action}"
        setting = SETTINGS[kind]
        with self._database.session() as session:
            lookup_request(session, scoped, fingerprint, expire=release_request, clock=utc_now)
            prior = session.scalar(select(CommandRow).where(CommandRow.request_key == scoped))
            state = _state(session)
            if not permitted(session, actor):
                raise AuthError("permission_denied", 403)
            if prior is not None:
                if prior.fingerprint != fingerprint:
                    raise AuthError("idempotency_conflict", 409)
                return operation(prior, state, utc_now())
            local = self._require_binding(session, target, source, setting, state)
            lock_radio(session, local.profile.native_id)
            now = utc_now()
            latest = _latest(session, target)
            if latest is not None and effective(latest, state, now)[0] in ACTIVE:
                raise AuthError("owner_operation_pending", 409)
            expires = now + (DEADLINE if local.remote is None else REMOTE_DEADLINE)
            if kind in OWNER_CHANGES:
                # A script cannot cut off a radio with the same request that changes a name.
                wanted = confirmation(setting, local.profile.native_id)
                if wanted is not None and (confirmed or "").strip().lower() != wanted.lower():
                    raise AuthError("owner_confirmation_required", 422)
                saved = self._read_for_edit(
                    session, state, target, setting, local, revision, value, now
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
                operation=kind,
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
                    "value": value,
                    **({"remote": asdict(local.remote)} if local.remote else {}),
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
        current: int,
        epoch: str,
        state: RuntimeState,
        now: datetime,
    ) -> bool:
        # A departed process cannot alter a replacement's job, even by rejecting it.
        if (
            row.state not in ACTIVE
            or str(row.epoch) != epoch
            or generation(row) != current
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
                local = self._require_binding(
                    session, row.target_id, profile.source_id, SETTINGS[row.operation], state
                )
                if row.request.get("enrollment_revision") != local.enrollment_revision:
                    reason = "owner_enrollment_revoked"
                elif (
                    local.profile != profile
                    or local.generation != current
                    or not _same(row, local, state)
                ):
                    reason = "owner_connection_unavailable"
            except AuthError as error:
                if error.code == "owner_connection_busy" and row.state == "owner_queued":
                    return False  # The radio reports its state for a moment. The request waits.
                reason = error.code
            except NodeNotFound:
                reason = "owner_connection_unavailable"
        if reason:
            loss(row, reason, now)
            _audit(session, row.actor_id, row.state, row.id, now)
        return reason is None

    def _restarted(
        self, session: Session, profile: OwnerProfile, current: int, state: RuntimeState
    ) -> OwnerJob | None:
        """Check a change after the restart it caused, on a later connection to the same radio."""
        row = session.scalar(
            select(CommandRow)
            .where(
                CommandRow.operation.in_(OWNER_CHANGES),
                CommandRow.source_id == profile.source_id,
                CommandRow.physical_id == profile.native_id,
                CommandRow.state == RESTARTING,
                CommandRow.epoch == state.epoch,
                CommandRow.changed_at <= utc_now() - RESTART_DELAY,
                cast(CommandRow.request["generation"].astext, BigInteger) < current,
                CommandRow.request["profile"].astext == selection_fingerprint(asdict(profile)),
            )
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if row is None or effective(row, state, utc_now())[0] != RESTARTING:
            return None
        setting = SETTINGS[row.operation]
        # The new connection may still be reporting its state. The next poll tries again.
        if self._bind(session, row.target_id, setting, state).refusal is not None:
            return None
        row.evidence = [{**row.evidence[0], "generation": current}]
        return self._job(row)

    @staticmethod
    def _job(row: CommandRow) -> OwnerJob:
        return OwnerJob(
            row.id,
            SETTING_ACTIONS[SETTINGS[row.operation]][row.operation in OWNER_CHANGES],
            row.request["enrollment_revision"],
            row.request["revision"],
            saved_value(row.request),
            row.evidence[0]["section"] if row.state == RESTARTING else None,
            RemoteTarget(**remote) if (remote := row.request.get("remote")) else None,
        )

    def claim(self, profile: OwnerProfile, generation: int, epoch: str) -> OwnerJob | None:
        if not any(profile.qualification in items for items in self._tested.values()):
            return None
        with self._database.session() as session:
            state = _state(session)
            radio = lock_radio(session, profile.native_id)
            in_flight = session.scalar(
                select(CommandRow.id)
                .where(
                    CommandRow.physical_id == profile.native_id,
                    CommandRow.state.in_(IN_FLIGHT_STATES),
                )
                .limit(1)
            )
            if in_flight is not None:
                return None
            if str(state.epoch) == epoch and (
                job := self._restarted(session, profile, generation, state)
            ):
                return job
            if owns_writer(session, profile.native_id, state, utc_now()):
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
            if "remote" in row.request or row.operation in OWNER_CHANGES:
                # A radio can announce a change by itself, so a change waits its turn as any
                # other transmission does. Reading the connected radio uses no airtime.
                now, last = utc_now(), radio.last_send_at
                if (last is not None and now < last + RADIO_INTERVAL) or (
                    radio.held_until is not None and now < radio.held_until
                ):
                    return None
                if "remote" in row.request:
                    radio.last_send_at = now
            row.state, row.changed_at = "owner_reading", utc_now()
            return self._job(row)

    def advance(
        self,
        job_id: str,
        profile: OwnerProfile,
        generation: int,
        epoch: str,
        stage: OwnerStage,
        section: str | None = None,
    ) -> bool:
        with self._database.session() as session:
            state = _state(session)
            # A command claim takes these two locks in the same order.
            radio = lock_radio(session, profile.native_id)
            row = lookup(session, job_id, lock=True)
            now = utc_now()
            if not self._admit(session, row, profile, generation, epoch, state, now):
                return False
            transitions = {
                "reading": "owner_reading",
                "writing": "owner_reading",
                "checking": "owner_writing",
                "restarting": "owner_writing",
            }
            if stage == "restarting" and row.state == RESTARTING:
                return True  # A later connection may read the radio again.
            # A check that got no answer may repeat its read.
            repeated = stage == "checking" and row.state == "owner_checking"
            if (
                (row.state != transitions[stage] and not repeated)
                or (stage != "reading" and row.operation not in OWNER_CHANGES)
                or (stage == "restarting") != (section is not None)
            ):
                return False
            row.state, row.changed_at = "owner_" + stage, now
            if section is not None:
                row.evidence = [{"section": section}]
            elif "remote" in row.request or stage == "writing":
                # Each request over the mesh uses airtime, and so can the change of a connected
                # radio. The next transmission waits again.
                radio.last_send_at = now
            return True

    def finish(
        self,
        job_id: str,
        profile: OwnerProfile,
        generation: int,
        epoch: str,
        state: OwnerEnd,
        code: str | None,
        value: str | int | None,
        revision: str | None,
    ) -> None:
        with self._database.session() as session:
            installation = _state(session)
            row = lookup(session, job_id, lock=True)
            now = utc_now()
            if not self._admit(session, row, profile, generation, epoch, installation, now):
                return
            settled = "owner_checking" if row.operation in OWNER_CHANGES else "owner_reading"
            setting = SETTINGS[row.operation]
            if row.operation in OWNER_CHANGES and setting in RESTARTING_SETTINGS:
                settled = RESTARTING
            wanted = saved_value(row.request)
            if setting == "restart" and isinstance(value, int) and isinstance(wanted, int):
                # The board can start once more while its port opens.
                wanted = max(wanted, value)
            if state == "verified" and (
                row.state != settled
                or value is None
                or revision is None
                or (row.operation in OWNER_CHANGES and not _reached(setting, wanted, value))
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
                        and code in {"owner_changed", "owner_readback_mismatch", *READ_ONLY}
                    )
                )
                and value is not None
                and revision is not None
            ):
                row.evidence = [
                    {
                        "value": value,
                        "revision": revision,
                        "read_at": now.isoformat(),
                        "generation": generation,
                        "blocked": code if code in READ_ONLY else None,
                    }
                ]
            _audit(session, row.actor_id, row.state, row.id, now)
