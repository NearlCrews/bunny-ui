"""The one call to GitHub that BunnyUI makes: the public list of its own releases.

A release counts only while GitHub shows it as stable. The publishing workflow marks it so after
its images passed every check and `latest` names them, because an update installs `latest`.

The request is the same for everyone. It contains no version of this installation, no identifier,
and nothing about the mesh. GitHub sees the internet address that it comes from. The answer is
data from outside, so a release that does not have the expected form is left out. Checked with a
real answer on January 1, 2027, and against:
https://docs.github.com/en/rest/releases/releases#list-releases
"""

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from http.client import HTTPException
from typing import Any, cast

from bunnyui.domain.release_notes import read_notes
from bunnyui.domain.updates import (
    Release,
    ReleaseList,
    UpdateCheckError,
    UpdateProblem,
    release,
    version_order,
)
from bunnyui.runtime.outbound_http import HttpAnswer, open_once

MOST_RELEASES = 20
RELEASES_URL = f"https://api.github.com/repos/NearlCrews/bunny-ui/releases?per_page={MOST_RELEASES}"
SECONDS = 10.0
MAX_ANSWER = 1024 * 1024
# GitHub answers with either one when an address has asked too often.
_LIMITED = {403, 429}

type Get = Callable[[str], HttpAnswer]


def get(url: str) -> HttpAnswer:
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "bunny-ui"})
        return open_once(request, SECONDS, MAX_ANSWER)
    except urllib.error.URLError, OSError, HTTPException:
        raise UpdateCheckError(UpdateProblem.UNREACHABLE) from None
    except ValueError:
        # The answer is too large.
        raise UpdateCheckError(UpdateProblem.INVALID) from None


class GitHubReleases:
    def __init__(self, get: Get = get) -> None:
        self._get = get

    def releases(self) -> ReleaseList:
        answer = self._get(RELEASES_URL)
        if answer.status in _LIMITED:
            raise UpdateCheckError(UpdateProblem.LIMITED)
        if answer.status != 200:
            raise UpdateCheckError(UpdateProblem.UNREACHABLE)
        try:
            listed: object = json.loads(answer.body)
        except ValueError, RecursionError:
            listed = None
        if not isinstance(listed, list):
            raise UpdateCheckError(UpdateProblem.INVALID)
        values = cast(list[object], listed)
        return ReleaseList(
            tuple(
                found for value in values[:MOST_RELEASES] if (found := _release(value)) is not None
            ),
            complete=len(values) < MOST_RELEASES,
        )


def _release(value: object) -> Release | None:
    """Read one stable release. Tests and drafts are not offered to anyone."""
    if not isinstance(value, dict):
        return None
    fields = cast(dict[str, Any], value)
    tag, published, body = (fields.get(name) for name in ("tag_name", "published_at", "body"))
    if fields.get("draft") is not False or fields.get("prerelease") is not False:
        return None
    if not isinstance(tag, str) or not isinstance(published, str) or not tag.startswith("v"):
        return None
    if version_order(tag[1:]) is None:
        return None
    try:
        at = datetime.fromisoformat(published)
        if at.tzinfo is None:
            return None
        at = at.astimezone(UTC)
    except ValueError, OverflowError:
        return None
    return release(tag[1:], at, read_notes(body if isinstance(body, str) else ""))
