"""What updates need from storage, and from the host that lists the releases."""

from typing import Protocol

from bunnyui.domain.updates import Release, UpdateRun, UpdateSettings


class ReleaseSource(Protocol):
    """One host with the public list of releases. It receives nothing about this installation."""

    def releases(self) -> tuple[Release, ...]: ...


class Updater(Protocol):
    """The helper on the host. It can update to the newest release, and nothing else."""

    def run(self) -> UpdateRun | None: ...

    def start(self) -> None: ...


class UpdateRepository(Protocol):
    def settings(self) -> UpdateSettings: ...

    def record_start(self, version: str, actor: str, request_key: str) -> None: ...

    def save(
        self,
        revision: int,
        check_enabled: bool,
        skipped_version: str | None,
        actor: str,
        request_key: str,
    ) -> None: ...
