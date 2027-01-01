"""The request to GitHub: always the same, and an answer that is not trusted.

No test reaches a real host. The answer has the form of the real one of January 1, 2027.
"""

import json
from collections.abc import Iterator
from contextlib import suppress
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from time import monotonic, sleep
from typing import Any

import pytest
from bunnyui.domain.updates import RELEASES_PAGE, UpdateCheckError, UpdateProblem
from bunnyui.runtime import github_releases
from bunnyui.runtime.github_releases import MOST_RELEASES, GitHubReleases
from bunnyui.runtime.outbound_http import HttpAnswer

from backend.tests.updates.test_release_notes import PUBLISHED


def entry(version: str, **changes: object) -> dict[str, object]:
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "published_at": "2027-01-09T12:00:00Z",
        "body": "- Fictional change",
        **changes,
    }


def source(value: object, status: int = 200) -> GitHubReleases:
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    return GitHubReleases(lambda _url: HttpAnswer(status, raw))


def versions(value: object) -> list[str]:
    return [found.version for found in source(value).releases().releases]


def problem(target: GitHubReleases) -> UpdateProblem:
    with pytest.raises(UpdateCheckError) as error:
        target.releases()
    return error.value.problem


def test_the_real_list() -> None:
    listed = source(PUBLISHED).releases()
    assert [found.version for found in listed.releases] == [f"0.1.{n}" for n in range(6, -1, -1)]
    assert listed.complete
    newest = listed.releases[0]
    assert newest.url == f"{RELEASES_PAGE}/tag/v0.1.6"
    assert newest.published_at.tzinfo is UTC
    assert newest.notes.blocks


@pytest.mark.parametrize(
    "changes",
    [
        {"draft": True},
        {"prerelease": True},
        {"prerelease": None},
        {"prerelease": 0},
        {"tag_name": "0.1.7"},
        {"tag_name": "v0.1.7-rc1"},
        {"tag_name": "v0.1"},
        {"tag_name": "v0.01.7"},
        {"tag_name": "v0.1.7\n"},
        {"tag_name": "v0.1.\u0667"},
        {"tag_name": "v0.1.9999999"},
        {"tag_name": "vv0.1.7"},
        {"tag_name": 7},
        {"tag_name": None},
        {"published_at": None},
        {"published_at": "soon"},
        {"published_at": "2027-01-09T12:00:00"},
        {"published_at": "0001-01-01T00:00:00+23:00"},
    ],
)
def test_an_entry_of_another_form_is_left_out(changes: dict[str, object]) -> None:
    assert versions([entry("0.1.7", **changes), None, "x", entry("0.1.6")]) == ["0.1.6"]


def test_notes_can_be_missing() -> None:
    found = source([entry("0.1.6", body=None), entry("0.1.5", body=["x"])]).releases().releases
    assert [item.notes.blocks for item in found] == [(), ()]


def test_a_full_page_can_hide_older_releases() -> None:
    listed = source([entry(f"0.{number}.0") for number in range(MOST_RELEASES + 5)]).releases()
    assert not listed.complete and len(listed.releases) == MOST_RELEASES
    assert source([]).releases().complete


@pytest.mark.parametrize(
    "value", [b"", b"<html>", b"[" * 100_000, {"message": "no"}, None, b"\xff"]
)
def test_a_list_of_another_form_is_refused(value: object) -> None:
    assert problem(source(value)) is UpdateProblem.INVALID


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, UpdateProblem.LIMITED),
        (429, UpdateProblem.LIMITED),
        (301, UpdateProblem.UNREACHABLE),
        (404, UpdateProblem.UNREACHABLE),
        (500, UpdateProblem.UNREACHABLE),
    ],
)
def test_a_refusal(status: int, expected: UpdateProblem) -> None:
    assert problem(source(PUBLISHED, status)) is expected


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    reply: dict[str, Any] = {"status": 200, "body": b"[]", "wait": 0.0, "seen": []}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            reply["seen"].append((self.path, dict(self.headers)))
            sleep(reply["wait"])
            self.send_response(reply["status"])
            self.send_header("Location", "/elsewhere")
            self.end_headers()
            # The client can be gone after its time.
            with suppress(OSError):
                self.wfile.write(reply["body"])

        def log_message(self, format: str, *args: object) -> None:
            return

    local = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    local.daemon_threads = True
    Thread(target=local.serve_forever, args=(0.05,), daemon=True).start()
    monkeypatch.setattr(
        github_releases, "RELEASES_URL", f"http://127.0.0.1:{local.server_port}/releases"
    )
    try:
        yield reply
    finally:
        local.shutdown()
        local.server_close()


def test_the_connection_says_nothing_more_and_is_bounded(
    server: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert GitHubReleases().releases().releases == ()
    ((path, headers),) = server["seen"]
    assert path == "/releases"
    assert headers.pop("Host").startswith("127.0.0.1:")
    assert headers == {
        "User-Agent": "bunny-ui",
        "Accept-Encoding": "identity",
        "Connection": "close",
    }
    server["status"] = 302
    assert problem(GitHubReleases()) is UpdateProblem.UNREACHABLE
    assert len(server["seen"]) == 2
    server.update(status=200, body=b" " * (github_releases.MAX_ANSWER + 1))
    assert problem(GitHubReleases()) is UpdateProblem.INVALID
    monkeypatch.setattr(github_releases, "SECONDS", 0.2)
    server.update(body=b"[]", wait=2.0)
    started = monotonic()
    assert problem(GitHubReleases()) is UpdateProblem.UNREACHABLE
    assert monotonic() - started < 1.5
    monkeypatch.setattr(github_releases, "RELEASES_URL", "http://127.0.0.1:9/")
    assert problem(GitHubReleases()) is UpdateProblem.UNREACHABLE


def test_the_time_of_a_release_is_in_utc() -> None:
    listed = source([entry("0.1.6", published_at="2027-01-09T14:00:00+02:00")]).releases()
    (found,) = listed.releases
    assert found.published_at == datetime(2027, 1, 9, 12, tzinfo=UTC)
