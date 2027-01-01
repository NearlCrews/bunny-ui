"""Whether there is a newer BunnyUI, and what an administrator decided about it."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime, timedelta
from threading import Lock

from bunnyui.domain.auth import Permission, Principal, require_permissions
from bunnyui.domain.command_routing import require_range
from bunnyui.domain.observations import utc_now
from bunnyui.domain.updates import (
    ReleaseList,
    UpdateCheckError,
    UpdateError,
    UpdateProblem,
    UpdateState,
    is_newer,
    newer_releases,
    version_order,
)
from bunnyui.domain.version import VERSION
from bunnyui.ports.updates import ReleaseSource, UpdateRepository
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
        self.found = ReleaseList()
        self.checked_at: datetime | None = None
        self.problem: UpdateProblem | None = None

    def _due(self) -> bool:
        # A clock that was set back must not stop the checks.
        now = self._clock()
        return self._asked_at is None or not self._asked_at <= now < self._asked_at + self._wait

    def refresh(self) -> None:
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
        clock: Callable[[], datetime] = utc_now,
        installed: str = VERSION,
    ) -> None:
        """Without a source, nothing is asked and there is nothing to update."""
        self._repository = repository
        self._watch = ReleaseWatch(source, clock) if source is not None else None
        self._local_build, self._command, self._installed = local_build, command, installed

    def state(self, principal: Principal) -> UpdateState:
        require_permissions(principal, Permission.ADMIN.value)
        if self._watch is None:
            return UpdateState(False, self._installed, self._local_build)
        settings = self._repository.settings()
        state = UpdateState(
            True,
            self._installed,
            self._local_build,
            settings.revision,
            settings.check_enabled,
            settings.skipped_version,
            command=self._command,
        )
        return self._checked(self._watch, state) if settings.check_enabled else state

    def _checked(self, watch: ReleaseWatch, state: UpdateState) -> UpdateState:
        watch.refresh()
        found = watch.found
        newer = newer_releases(found.releases, self._installed)
        # Older notes are missing only if the oldest release of the list is a newer one, too.
        reaches = any(not is_newer(item.version, self._installed) for item in found.releases)
        skipped = state.skipped_version
        return replace(
            state,
            checked_at=watch.checked_at,
            problem=watch.problem,
            releases=newer,
            more_releases=bool(newer) and not found.complete and not reaches,
            notice=bool(newer) and (skipped is None or is_newer(newer[0].version, skipped)),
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
        return self.state(principal)
