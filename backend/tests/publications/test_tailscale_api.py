"""The few calls that the stored key is used for, and what must never happen with it."""

import threading
from collections.abc import Generator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from bunnyui.domain.publications import TAG
from bunnyui.runtime import tailscale_api
from bunnyui.runtime.tailscale_api import Answer, TailscaleApi, TailscaleError

from .support import EXPIRES, JOIN_KEY, TOKEN, FakeTailnet

SECRET = TOKEN.rsplit("-", 1)[1]


def test_the_expiry_date_needs_only_the_public_part_of_the_token() -> None:
    tailnet = FakeTailnet()
    assert tailnet.api(TOKEN).expiry() == EXPIRES
    assert tailnet.calls == [("GET", "/tailnet/-/keys/kFICTIONAL1CNTRL")]
    assert SECRET not in repr(tailnet.api(TOKEN)) + str(tailnet.calls)


@pytest.mark.parametrize("form", ["tskey-api-", "tskey-api-../devices-x", "nothing"])
def test_a_token_of_another_form_reaches_no_other_path(form: str) -> None:
    tailnet = FakeTailnet()
    with pytest.raises(TailscaleError, match="invalid_id"):
        tailnet.api(form).expiry()
    assert tailnet.calls == []


def test_a_join_key_is_for_one_device_five_minutes_and_one_tag() -> None:
    tailnet = FakeTailnet()
    assert tailnet.api(TOKEN).create_join_key("ht-fictional") == JOIN_KEY
    (body,) = tailnet.bodies
    assert body["expirySeconds"] == 300 and body["keyType"] == "auth"
    assert len(body["description"]) <= 50
    assert body["capabilities"]["devices"]["create"] == {
        "reusable": False,
        "ephemeral": False,
        "preauthorized": True,
        "tags": [TAG],
    }


def test_failures_have_their_own_codes() -> None:
    tailnet = FakeTailnet()
    tailnet.refuses_tag = True
    with pytest.raises(TailscaleError, match="tag_refused"):
        tailnet.api(TOKEN).create_join_key("ht-fictional")
    tailnet.refuses_token = True
    with pytest.raises(TailscaleError, match="refused"):
        tailnet.api(TOKEN).create_join_key("ht-fictional")


@pytest.mark.parametrize(
    ("status", "code"), [(429, "unreachable"), (503, "unreachable"), (403, "refused")]
)
def test_only_a_clear_refusal_counts_as_one(status: int, code: str) -> None:
    def send(_token: str, _method: str, _path: str, _body: dict[str, Any] | None) -> Answer:
        return Answer(status, {})

    with pytest.raises(TailscaleError, match=code):
        TailscaleApi(TOKEN, send).expiry()


def test_only_a_device_with_exactly_our_tag_can_be_deleted() -> None:
    tailnet = FakeTailnet()
    tailnet.add("nOURSCNTRL", "ht-fictional")
    tailnet.add("nOTHERCNTRL", "fixture-gateway", "tag:server")
    tailnet.add("nSHAREDCNTRL", "shared", TAG, "tag:server")
    api = tailnet.api(TOKEN)
    for device_id in ("nOTHERCNTRL", "nSHAREDCNTRL"):
        with pytest.raises(TailscaleError, match="not_our_device"):
            api.delete_device(device_id)
    with pytest.raises(TailscaleError, match="invalid_id"):
        api.delete_device("nOURSCNTRL/../nOTHERCNTRL")
    api.delete_device("nOURSCNTRL")
    # Already gone is as good as deleted.
    api.delete_device("nOURSCNTRL")
    assert sorted(tailnet.devices) == ["nOTHERCNTRL", "nSHAREDCNTRL"]
    assert tailnet.made("DELETE") == ["/device/nOURSCNTRL"]


@contextmanager
def server(status: int, body: bytes, location: str | None = None) -> Generator[list[str | None]]:
    seen: list[str | None] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization"))
            self.send_response(status)
            if location is not None:
                self.send_header("Location", location)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            pass

    http = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=http.serve_forever)
    thread.start()
    try:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(tailscale_api, "API", f"http://127.0.0.1:{http.server_port}")
            yield seen
    finally:
        http.shutdown()
        thread.join()
        http.server_close()


def test_a_real_request_carries_the_token_and_reads_an_object() -> None:
    with server(200, b'{"expires": "2027-03-25T14:38:36Z"}') as seen:
        assert TailscaleApi(TOKEN).expiry() == EXPIRES
    assert seen == [f"Bearer {TOKEN}"]


def test_a_redirect_is_refused_and_the_token_goes_nowhere_else() -> None:
    with (
        server(200, b"{}") as elsewhere,
        server(302, b"", location=tailscale_api.API + "/stolen") as seen,
        pytest.raises(TailscaleError, match="refused"),
    ):
        TailscaleApi(TOKEN).expiry()
    assert len(seen) == 1 and elsewhere == []


@pytest.mark.parametrize("body", [b"<html>", b"[]", b""])
def test_an_answer_that_is_no_object_does_not_end_the_keeper(body: bytes) -> None:
    with server(200, body):
        assert TailscaleApi(TOKEN).expiry() is None


def test_an_unreachable_service_says_so_without_the_token() -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(tailscale_api, "API", "http://127.0.0.1:1")
        with pytest.raises(TailscaleError, match="unreachable") as caught:
            TailscaleApi(TOKEN).expiry()
    assert SECRET not in repr(caught.value) and caught.value.__cause__ is None
