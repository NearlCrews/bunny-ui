"""Releases of BunnyUI: which ones are newer than this one, and what a person decided."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from re import compile as pattern
from typing import Literal

from bunnyui.domain.release_notes import Notes

RELEASES_PAGE = "https://github.com/NearlCrews/bunny-ui/releases"
_VERSION = pattern(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")


class UpdateProblem(StrEnum):
    UNREACHABLE = "unreachable"
    LIMITED = "limited"
    INVALID = "invalid"


class UpdateCheckError(Exception):
    """The list of releases could not be read."""

    def __init__(self, problem: UpdateProblem) -> None:
        super().__init__(problem.value)
        self.problem = problem


class UpdateError(ValueError):
    """A request about updates that is refused, with a public code."""

    def __init__(self, code: str, status: int = 422) -> None:
        super().__init__(code)
        self.code, self.status = code, status


def version_order(version: str) -> tuple[int, int, int] | None:
    """Return what orders a version. Anything but three numbers, such as a test, has no order."""
    found = _VERSION.fullmatch(version)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def is_newer(version: str, than: str) -> bool:
    one, other = version_order(version), version_order(than)
    return one is not None and (other is None or one > other)


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    published_at: datetime
    notes: Notes


def release(version: str, published_at: datetime, notes: Notes) -> Release:
    """Describe a release. Its address is made here, and not taken from an answer."""
    return Release(version, f"{RELEASES_PAGE}/tag/v{version}", published_at, notes)


def newer_releases(listed: Iterable[Release], installed: str) -> tuple[Release, ...]:
    """Return the releases after this version, the newest one first."""
    found = {release.version: release for release in listed if is_newer(release.version, installed)}
    return tuple(
        sorted(found.values(), key=lambda item: version_order(item.version) or (), reverse=True)
    )


@dataclass(frozen=True)
class UpdateSettings:
    revision: int = 0
    check_enabled: bool = True
    skipped_version: str | None = None


@dataclass(frozen=True)
class UpdateRun:
    """An update that the button started. One that worked leaves nothing behind."""

    state: Literal["running", "failed"]
    started_at: datetime
    reason: str | None
    # What returns to the version from before. Without it, the same update can be repeated.
    back: str | None
    # Whether the version from before runs again, with its data.
    returned: bool


@dataclass(frozen=True)
class UpdateState:
    installed: str
    # Built from the source, so that it can already contain a part of the next release.
    local_build: bool
    revision: int
    check_enabled: bool
    skipped_version: str | None
    # The last time that GitHub answered, and what went wrong after that.
    checked_at: datetime | None
    problem: UpdateProblem | None
    # After the installed version, the newest one first.
    releases: tuple[Release, ...]
    # Whether to point at the newest release. It is false for one that a person skipped.
    notice: bool
    # What updates this installation. Without it, the installer did not start BunnyUI.
    command: str | None
    # Whether this page can start the update, the last update that it started, and the file on
    # the host with its messages.
    button: bool
    run: UpdateRun | None
    log: str | None
