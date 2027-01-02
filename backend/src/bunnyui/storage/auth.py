"""Transactional PostgreSQL authentication repository."""

from collections.abc import Iterable
from datetime import datetime, timedelta
from uuid import uuid4

from bunnyui.domain.auth import AuditEntry, AuthError, Credential, Owner, Session, digest
from bunnyui.ports.auth import LoginAttempt
from sqlalchemy import case, delete, or_, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as SQLSession
from sqlalchemy.sql.elements import ColumnElement

from .analysis_endings import end_access
from .auth_tables import AuditRow, CredentialRow, IssueRow, OwnerRow, RateRow, SessionRow
from .database import Database
from .summary_endings import revoke_summary_access

# Reserve and refund sign-in slots in this order to avoid deadlocks.
ADDRESS_BUCKET, PAIR_BUCKET, ACCOUNT_BUCKET = "address:", "pair:", "account:"
LOGIN_WINDOW_SECONDS = 900
EXPIRED_BATCH = 10
# Guesses are limited for one account from one address, so that another host cannot use up the
# attempts of the owner. The ceiling of the account is for guesses from many addresses, and needs
# 30 of them, because each address stops at 10.
ADDRESS_ATTEMPTS, PAIR_ATTEMPTS, ACCOUNT_ATTEMPTS = 30, 10, 300
SESSION_IDLE = timedelta(days=30)


def _validate_page_limit(limit: int) -> None:
    if not 1 <= limit <= 201:
        raise ValueError("page limit must be between 1 and 201")


def _session(row: SessionRow) -> Session:
    return Session(
        row.id, row.token_hash, row.created_at, row.last_seen_at, row.expires_at, row.revoked_at
    )


def _credential(row: CredentialRow) -> Credential:
    return Credential(
        row.id,
        row.token_hash,
        row.name,
        tuple(row.scopes),
        row.created_at,
        row.expires_at,
        row.last_used_at,
        row.revoked_at,
    )


def _audit(
    session: SQLSession, actor: str, action: str, target: str, result: str, now: datetime
) -> None:
    session.add(
        AuditRow(
            id=str(uuid4()),
            occurred_at=now,
            actor_id=actor,
            action=action,
            target_id=target,
            result=result,
        )
    )


def _open_session(session: SQLSession, token_hash: str, now: datetime) -> Session:
    row = SessionRow(
        id=str(uuid4()),
        token_hash=token_hash,
        created_at=now,
        last_seen_at=now,
        expires_at=now + timedelta(days=90),
    )
    session.add(row)
    session.flush()
    _audit(session, f"session:{row.id}", "auth.login", "owner", "completed", now)
    return _session(row)


def _revoke_all_access(session: SQLSession, now: datetime) -> None:
    """End every session, API credential, and open question, and forget the replays of them."""
    session.execute(
        update(SessionRow).where(SessionRow.revoked_at.is_(None)).values(revoked_at=now)
    )
    session.execute(
        update(CredentialRow).where(CredentialRow.revoked_at.is_(None)).values(revoked_at=now)
    )
    session.execute(delete(IssueRow))
    end_access(session, now)
    revoke_summary_access(session, now)


def _session_filter(id: str, now: datetime) -> tuple[ColumnElement[bool], ...]:
    return (
        SessionRow.id == id,
        SessionRow.revoked_at.is_(None),
        SessionRow.expires_at > now,
        SessionRow.last_seen_at > now - SESSION_IDLE,
    )


def _credential_filter(id: str, now: datetime) -> tuple[ColumnElement[bool], ...]:
    return (
        CredentialRow.id == id,
        CredentialRow.revoked_at.is_(None),
        or_(CredentialRow.expires_at.is_(None), CredentialRow.expires_at > now),
    )


def access_until(session: SQLSession, actor: str, now: datetime) -> datetime | None:
    """Return when the access of a caller ends by itself, and hold off its revocation.

    A revocation waits for this transaction, and then finds what the transaction started. Read
    the access before any run is locked, because a revocation locks them in this order too.
    """
    kind, _, id = actor.partition(":")
    if kind == "session":
        row = session.scalar(
            select(SessionRow).where(*_session_filter(id, now)).with_for_update(read=True)
        )
        if row is not None:
            return min(row.expires_at, row.last_seen_at + SESSION_IDLE)
    elif kind == "credential":
        credential = session.scalar(
            select(CredentialRow).where(*_credential_filter(id, now)).with_for_update(read=True)
        )
        if credential is not None:
            return credential.expires_at
    raise AuthError("authentication_required")


class PostgresAuthRepository:
    def __init__(self, database: Database) -> None:
        self.database = database

    def owner(self) -> Owner | None:
        with self.database.session() as session:
            row = session.get(OwnerRow, 1)
            return Owner(row.username, row.password_hash) if row else None

    def claim_owner(
        self, username: str, password_hash: str, token_hash: str, now: datetime
    ) -> Session:
        """Create the owner and the first session together, or neither."""
        with self.database.session() as session:
            session.add(
                OwnerRow(id=1, username=username, password_hash=password_hash, created_at=now)
            )
            try:
                session.flush()
            except IntegrityError as exc:
                # Only the owner row means "already claimed". A later failure stays distinct.
                raise AuthError("setup_complete", 409) from exc
            _audit(session, "setup", "auth.setup", "owner", "completed", now)
            return _open_session(session, token_hash, now)

    @staticmethod
    def _consume(
        session: SQLSession, key: str, now: datetime, seconds: int, limit: int
    ) -> datetime | None:
        """Take one slot and return its window, or None without counting a refused attempt."""
        expired = RateRow.window_start <= now - timedelta(seconds=seconds)
        statement = insert(RateRow).values(key=key, window_start=now, count=1)
        return session.execute(
            statement.on_conflict_do_update(
                index_elements=[RateRow.key],
                set_={
                    "window_start": case((expired, now), else_=RateRow.window_start),
                    "count": case((expired, 1), else_=RateRow.count + 1),
                },
                where=or_(expired, RateRow.count < limit),
            ).returning(RateRow.window_start)
        ).scalar_one_or_none()

    @staticmethod
    def _refund(session: SQLSession, slots: Iterable[tuple[str, datetime]]) -> None:
        for key, window in slots:
            session.execute(
                update(RateRow)
                .where(RateRow.key == key, RateRow.window_start == window, RateRow.count > 0)
                .values(count=RateRow.count - 1)
            )

    def admit_login(self, account: str, address: str, now: datetime) -> LoginAttempt | None:
        with self.database.session() as session:
            # Anyone can make up names, and each one leaves rows. Each attempt removes more
            # expired rows than it can add, so the table stays as small as one window.
            expired = (
                select(RateRow.key)
                .where(RateRow.window_start <= now - timedelta(seconds=LOGIN_WINDOW_SECONDS))
                .limit(EXPIRED_BATCH)
                .with_for_update(skip_locked=True)
            )
            session.execute(
                delete(RateRow)
                .where(RateRow.key.in_(expired))
                .execution_options(synchronize_session=False)
            )
        # Release the arbitrary cleanup locks before taking slots in order.
        slots: list[tuple[str, datetime]] = []
        with self.database.session() as session:
            for key, limit in (
                (ADDRESS_BUCKET + address, ADDRESS_ATTEMPTS),
                (f"{PAIR_BUCKET}{account}:{address}", PAIR_ATTEMPTS),
                (ACCOUNT_BUCKET + account, ACCOUNT_ATTEMPTS),
            ):
                window = self._consume(session, key, now, LOGIN_WINDOW_SECONDS, limit)
                if window is None:
                    # No password was checked, so this is not a failed sign-in.
                    self._refund(session, slots)
                    return None
                slots.append((key, window))
        return LoginAttempt(tuple(slots))

    def admit_request(self, actor: str, now: datetime) -> bool:
        with self.database.session() as session:
            return self._consume(session, f"request:{actor}", now, 60, 240) is not None

    def create_session(
        self,
        token_hash: str,
        now: datetime,
        expected_hash: str,
        rehashed: str | None,
        attempt: LoginAttempt | None = None,
    ) -> Session:
        with self.database.session() as session:
            owner = session.execute(
                select(OwnerRow).where(OwnerRow.id == 1).with_for_update()
            ).scalar_one()
            if owner.password_hash != expected_hash:
                raise AuthError("invalid_credentials")
            if rehashed:
                owner.password_hash = rehashed
            if attempt is not None:
                # The credit commits with the session. Any other outcome stays counted.
                self._refund(session, attempt.slots)
            return _open_session(session, token_hash, now)

    def session(self, *, token_hash: str | None = None, id: str | None = None) -> Session | None:
        with self.database.session() as session:
            query = (
                select(SessionRow).where(SessionRow.token_hash == token_hash)
                if token_hash
                else select(SessionRow).where(SessionRow.id == id)
            )
            row = session.execute(query).scalar_one_or_none()
            return _session(row) if row else None

    def touch_session(self, id: str, now: datetime) -> bool:
        with self.database.session() as session:
            return (
                session.execute(
                    update(SessionRow)
                    .where(*_session_filter(id, now))
                    .values(last_seen_at=now)
                    .returning(SessionRow.id)
                ).scalar_one_or_none()
                is not None
            )

    def valid_session(self, id: str, now: datetime) -> bool:
        with self.database.session() as session:
            return (
                session.scalar(select(SessionRow.id).where(*_session_filter(id, now))) is not None
            )

    def sessions(
        self, limit: int = 50, before: tuple[datetime, str] | None = None
    ) -> tuple[Session, ...]:
        _validate_page_limit(limit)
        statement = (
            select(SessionRow)
            .order_by(SessionRow.created_at.desc(), SessionRow.id.desc())
            .limit(limit)
        )
        if before is not None:
            statement = statement.where(tuple_(SessionRow.created_at, SessionRow.id) < before)
        with self.database.session() as session:
            return tuple(_session(row) for row in session.scalars(statement))

    def revoke_session(self, id: str, actor: str, now: datetime) -> None:
        with self.database.session() as session:
            row = session.get(SessionRow, id)
            if row is None:
                raise AuthError("not_found", 404)
            if row.revoked_at is None:
                row.revoked_at = now
                session.flush()
                end_access(session, now, f"session:{id}")
                _audit(session, actor, "auth.session.revoke", id, "completed", now)

    def credential(
        self, *, token_hash: str | None = None, id: str | None = None
    ) -> Credential | None:
        with self.database.session() as session:
            query = (
                select(CredentialRow).where(CredentialRow.token_hash == token_hash)
                if token_hash
                else select(CredentialRow).where(CredentialRow.id == id)
            )
            row = session.execute(query).scalar_one_or_none()
            return _credential(row) if row else None

    def touch_credential(self, id: str, now: datetime) -> bool:
        with self.database.session() as session:
            return (
                session.execute(
                    update(CredentialRow)
                    .where(*_credential_filter(id, now))
                    .values(last_used_at=now)
                    .returning(CredentialRow.id)
                ).scalar_one_or_none()
                is not None
            )

    def valid_credential(self, id: str, now: datetime) -> bool:
        with self.database.session() as session:
            return (
                session.scalar(select(CredentialRow.id).where(*_credential_filter(id, now)))
                is not None
            )

    def credentials(
        self, limit: int = 50, before: tuple[datetime, str] | None = None
    ) -> tuple[Credential, ...]:
        _validate_page_limit(limit)
        statement = (
            select(CredentialRow)
            .order_by(CredentialRow.created_at.desc(), CredentialRow.id.desc())
            .limit(limit)
        )
        if before is not None:
            statement = statement.where(tuple_(CredentialRow.created_at, CredentialRow.id) < before)
        with self.database.session() as session:
            return tuple(_credential(row) for row in session.scalars(statement))

    def issue_credential(
        self,
        *,
        actor: str,
        key: str,
        fingerprint: str,
        token_hash: str,
        name: str,
        scopes: tuple[str, ...],
        expires_at: datetime | None,
        now: datetime,
    ) -> tuple[Credential, bool]:
        identity = digest(f"{actor}:credential.create:{key}")
        lock_id = int.from_bytes(bytes.fromhex(identity)[:8], "big", signed=True)
        with self.database.session() as session:
            session.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": lock_id})
            # Recovery holds this row exclusively. A request that was authenticated before
            # recovery must not add a credential after recovery has revoked them all.
            session.execute(select(OwnerRow.id).where(OwnerRow.id == 1).with_for_update(read=True))
            issuer = _session_filter(actor.removeprefix("session:"), now)
            if (
                session.scalar(select(SessionRow.id).where(*issuer).with_for_update(read=True))
                is None
            ):
                raise AuthError("authentication_required")
            issue = session.get(IssueRow, identity)
            if issue and issue.created_at > now - timedelta(hours=24):
                if issue.fingerprint != fingerprint:
                    raise AuthError("idempotency_conflict", 409)
                row = session.get(CredentialRow, issue.credential_id)
                if row is None:
                    raise AuthError("not_found", 404)
                return _credential(row), True
            if issue:
                session.delete(issue)
                session.flush()
            row = CredentialRow(
                id=str(uuid4()),
                token_hash=token_hash,
                name=name,
                scopes=list(scopes),
                created_at=now,
                expires_at=expires_at,
            )
            session.add(row)
            session.flush()
            session.add(
                IssueRow(
                    key=identity, fingerprint=fingerprint, credential_id=row.id, created_at=now
                )
            )
            _audit(session, actor, "auth.credential.create", row.id, "completed", now)
            return _credential(row), False

    def revoke_credential(self, id: str, actor: str, now: datetime) -> None:
        with self.database.session() as session:
            row = session.get(CredentialRow, id)
            if row is None:
                raise AuthError("not_found", 404)
            if row.revoked_at is None:
                row.revoked_at = now
                session.flush()
                end_access(session, now, f"credential:{id}")
                revoke_summary_access(session, now, f"credential:{id}")
                _audit(session, actor, "auth.credential.revoke", id, "completed", now)

    def audit(self, actor: str, action: str, target: str, result: str, now: datetime) -> None:
        with self.database.session() as session:
            _audit(session, actor, action, target, result, now)

    def audit_entries(
        self,
        limit: int = 100,
        before: tuple[datetime, str] | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> tuple[AuditEntry, ...]:
        _validate_page_limit(limit)
        statement = (
            select(AuditRow).order_by(AuditRow.occurred_at.desc(), AuditRow.id.desc()).limit(limit)
        )
        if before is not None:
            statement = statement.where(tuple_(AuditRow.occurred_at, AuditRow.id) < before)
        if since is not None:
            statement = statement.where(AuditRow.occurred_at >= since)
        if until is not None:
            statement = statement.where(AuditRow.occurred_at < until)
        with self.database.session() as session:
            return tuple(
                AuditEntry(
                    row.id, row.occurred_at, row.actor_id, row.action, row.target_id, row.result
                )
                for row in session.scalars(statement)
            )

    def change_password(
        self,
        session_id: str,
        expected_hash: str,
        password_hash: str,
        now: datetime,
        attempt: LoginAttempt,
    ) -> None:
        with self.database.session() as session:
            # A sign-in with the old password waits here, and then finds another hash.
            owner = session.execute(
                select(OwnerRow).where(OwnerRow.id == 1).with_for_update()
            ).scalar_one()
            if owner.password_hash != expected_hash:
                raise AuthError("current_password_incorrect", 422)
            if session.scalar(select(SessionRow.id).where(*_session_filter(session_id, now))) is (
                None
            ):
                raise AuthError("authentication_required")
            owner.password_hash = password_hash
            others = session.scalars(
                select(SessionRow)
                .where(SessionRow.id != session_id, SessionRow.revoked_at.is_(None))
                .order_by(SessionRow.id)
                .with_for_update()
            ).all()
            for row in others:
                row.revoked_at = now
            session.flush()
            for row in others:
                end_access(session, now, f"session:{row.id}")
            self._refund(session, attempt.slots)
            _audit(
                session, f"session:{session_id}", "auth.password.change", "owner", "completed", now
            )

    def recover(self, password_hash: str, now: datetime) -> None:
        with self.database.session() as session:
            owner = session.execute(
                select(OwnerRow).where(OwnerRow.id == 1).with_for_update()
            ).scalar_one_or_none()
            if owner is None:
                raise AuthError("setup_required", 409)
            owner.password_hash = password_hash
            _revoke_all_access(session, now)
            # Local recovery must end a sign-in lockout. Request budgets are separate.
            for bucket in (ADDRESS_BUCKET, PAIR_BUCKET, ACCOUNT_BUCKET):
                session.execute(delete(RateRow).where(RateRow.key.startswith(bucket)))
            _audit(session, "local-recovery", "auth.recover", "owner", "completed", now)

    def revoke_all(self, now: datetime) -> None:
        with self.database.session() as session:
            _revoke_all_access(session, now)
            _audit(session, "local-restore", "auth.restore.revoke", "all", "completed", now)
