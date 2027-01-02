"""Whether there is a newer BunnyUI, and what an administrator decided about it."""

from collections.abc import Callable
from datetime import datetime, timedelta
from threading import Lock

from bunnyui.domain.auth import AuthError, Permission, Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.updates import (
    Release,
    UpdateCheckError,
    UpdateError,
    UpdateProblem,
    UpdateState,
    is_newer,
    newer_releases,
    version_order,
)
from bunnyui.domain.version import VERSION
from bunnyui.ports.updates import ReleaseSource, Updater, UpdateRepository
from bunnyui.services.auth import actor_id

CHECK_EVERY = timedelta(hours=6)
RETRY_AFTER = timedelta(minutes=10)
LIMITED_WAIT = timedelta(hours=1)
# Another request can already ask. After this time, a caller gets what is known.
WAIT_SECONDS = 12.0


class ReleaseWatch:
    """Keep the last answer in memory, and ask again only when someone looks and it is old."""

    def __init__(self, source: ReleaseSource, clock: Callable[[], datetime]) -> None:
        self._source, self._clock, self._lock = source, clock, Lock()
        self._asked_at: datetime | None = None
        self._wait = CHECK_EVERY
        self.found: tuple[Release, ...] = ()
        self.checked_at: datetime | None = None
        self.problem: UpdateProblem | None = None

    def _due(self) -> bool:
        # A clock that was set back must not stop the checks.
        now = self._clock()
        return self._asked_at is None or not self._asked_at <= now < self._asked_at + self._wait

    def refresh(self, *, now: bool = False) -> None:
        """Ask if the last answer is old. Before an update starts, ask in any case."""
        if now:
            self._asked_at = None
        if not self._due() or not self._lock.acquire(timeout=WAIT_SECONDS):
            return
        try:
            # The request before this one may have brought the answer.
            if self._due():
                self._ask()
        finally:
            self._lock.release()

    def _ask(self) -> None:
        try:
            self.found = self._source.releases()
        except UpdateCheckError as error:
            self.problem = error.problem
            self._wait = LIMITED_WAIT if error.problem is UpdateProblem.LIMITED else RETRY_AFTER
            self._asked_at = self._clock()
        else:
            self.problem, self._wait = None, CHECK_EVERY
            self._asked_at = self.checked_at = self._clock()


class UpdateService:
    def __init__(
        self,
        repository: UpdateRepository,
        source: ReleaseSource | None,
        *,
        local_build: bool = True,
        command: str | None = None,
        updater: Updater | None = None,
        log: str | None = None,
        clock: Callable[[], datetime] = utc_now,
        installed: str = VERSION,
    ) -> None:
        """Without a source, nothing is asked and there is nothing to update."""
        self._repository = repository
        self._watch = ReleaseWatch(source, clock) if source is not None else None
        self._local_build, self._command, self._installed = local_build, command, installed
        self._updater, self._log = updater, log

    def state(self, principal: Principal) -> UpdateState | None:
        require_permissions(principal, Permission.ADMIN.value)
        return self._state(self._watch) if self._watch is not None else None

    def _state(self, watch: ReleaseWatch) -> UpdateState:
        settings = self._repository.settings()
        if settings.check_enabled:
            watch.refresh()
        newer = newer_releases(watch.found, self._installed) if settings.check_enabled else ()
        skipped = settings.skipped_version
        return UpdateState(
            installed=self._installed,
            local_build=self._local_build,
            revision=settings.revision,
            check_enabled=settings.check_enabled,
            skipped_version=skipped,
            checked_at=watch.checked_at,
            problem=watch.problem if settings.check_enabled else None,
            releases=newer,
            notice=bool(newer) and (skipped is None or is_newer(newer[0].version, skipped)),
            command=self._command,
            button=self._updater is not None,
            run=self._updater.run() if self._updater is not None else None,
            log=self._log,
        )

    def save(
        self,
        principal: Principal,
        revision: int,
        check_enabled: bool,
        skipped_version: str | None,
        request_key: str,
    ) -> UpdateState:
        require_permissions(principal, Permission.ADMIN.value)
        if self._watch is None:
            raise UpdateError("updates_unavailable", 409)
        require_range(revision, 0, 2**31 - 1, "invalid_revision")
        if skipped_version is not None and version_order(skipped_version) is None:
            raise UpdateError("invalid_version")
        self._repository.save(
            revision, check_enabled, skipped_version, actor_id(principal), request_key
        )
        return self._state(self._watch)

    def start(self, principal: Principal, version: str, request_key: str) -> UpdateState:
        """Start the update to the release that the person saw, if it is still the newest one."""
        require_permissions(principal, Permission.ADMIN.value)
        if principal.kind != "session":
            raise AuthError("browser_session_required", 403)
        if self._watch is None or self._updater is None:
            raise UpdateError("update_button_off", 409)
        if (run := self._updater.run()) is not None and run.state == "running":
            raise UpdateError("update_running", 409)
        if not self._repository.settings().check_enabled:
            raise UpdateError("update_changed", 409)
        # A release can be taken back. Then nobody may start it from an old page.
        self._watch.refresh(now=True)
        if self._watch.problem is not None:
            raise UpdateError("update_check_failed", 503)
        newer = newer_releases(self._watch.found, self._installed)
        if not newer or newer[0].version != version:
            raise UpdateError("update_changed", 409)
        if self._repository.record_start(version, actor_id(principal), request_key):
            self._updater.start()
        return self._state(self._watch)
