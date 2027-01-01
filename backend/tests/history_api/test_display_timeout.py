"""Exercise the second radio setting through authenticated HTTP and real queue transactions."""

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.observations import utc_now
from bunnyui.domain.owner_management import OwnerJob, TestedRadios
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.database import Database
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.source_tables import SourceHealthRow

from backend.tests.direct.test_runtime import SOURCE, project
from backend.tests.evidence.support import downgrade
from backend.tests.history_api.test_owner_management import (
    FIXTURE,
    QUALIFIED,
    OwnerHarness,
    open_owner,
    report,
)

BOTH: TestedRadios = {**QUALIFIED, "display": {FIXTURE: 600}}
SENT = "a" * 64


@pytest.fixture
def h(database: Database) -> Iterator[OwnerHarness]:
    """The same fictional radio, tested for both settings."""
    with open_owner(database, BOTH) as harness:
        yield harness


@pytest.fixture
def display(h: OwnerHarness) -> str:
    base = h.base + "/settings/display"
    allow(h, base, True)
    return base


def allow(h: OwnerHarness, base: str, enabled: bool) -> None:
    whole, h.base = h.base, base
    try:
        reply = h.set_enrollment(enabled)
    finally:
        h.base = whole
    assert reply.status_code == 200 and reply.json()["enrolled"] is enabled, reply.text


def read(h: OwnerHarness, base: str, seconds: int = 600, revision: str = "first") -> None:
    id = h.post(base + "/reads", {"source_id": SOURCE}).json()["id"]
    assert (job := h.store.claim(h.profile, h.generation, h.epoch)) and job.id == id
    assert job.action == "display_read"
    h.store.finish(id, h.profile, h.generation, h.epoch, "verified", None, seconds, revision)


def edit(seconds: Any = 45, revision: str = "first") -> dict[str, Any]:
    return {"source_id": SOURCE, "value": seconds, "revision": revision}


def send(h: OwnerHarness, base: str) -> str:
    """Take a change to the point where the radio accepted it and is about to restart."""
    id = h.post(base + "/changes", edit()).json()["id"]
    args = (h.profile, h.generation, h.epoch)
    assert (job := h.store.claim(*args)) and (job.value, job.expected_section) == (45, None)
    assert h.store.advance(id, *args, "reading")
    assert not h.store.advance(id, *args, "restarting", SENT)
    assert h.store.advance(id, *args, "writing")
    assert not h.store.advance(id, *args, "restarting")
    assert h.store.advance(id, *args, "restarting", SENT)
    return id


def reconnect(h: OwnerHarness) -> None:
    runtime = SourceRuntimeRepository(h.api.database)
    current = runtime.start_generation(SOURCE, 2)
    report(runtime, current, h.profile)
    project(h.api.database)
    h.generation = current.generation


def wait(h: OwnerHarness, id: str, seconds: float) -> None:
    with h.api.database.session() as session:
        session.get_one(CommandRow, id).changed_at = utc_now() - timedelta(seconds=seconds)


def claim(h: OwnerHarness) -> OwnerJob | None:
    return h.store.claim(h.profile, h.generation, h.epoch)


def test_name_access_does_not_extend_to_the_display(h: OwnerHarness) -> None:
    base = h.base + "/settings/display"
    assert h.set_enrollment(True).json()["enrolled"]
    view = h.api.read(base)
    assert view["explanation"] == "Reads and changes need your approval on this connection."
    assert view["form"]["choices"][0] == {"value": 0, "label": "Firmware default (10 minutes)"}
    assert h.post(base + "/reads", {"source_id": SOURCE}).status_code == 409
    assert h.api.read(h.base)["settings"] == [
        {"setting": "name", "text": "No saved read"},
        {"setting": "display", "text": view["explanation"]},
    ]
    allow(h, base, True)
    allow(h, h.base, False)
    assert h.api.read(base)["available"] and not h.api.read(h.base)["available"]


def test_a_radio_without_a_tested_display_offers_nothing(database: Database) -> None:
    with open_owner(database) as candidate:
        check_nothing_offered(candidate)


def check_nothing_offered(candidate: OwnerHarness) -> None:
    base = candidate.base + "/settings/display"
    settings = candidate.api.read(candidate.base)["settings"]
    assert [item["setting"] for item in settings] == ["name"]
    view = candidate.api.read(base)
    assert "has not tested" in view["explanation"] and not view["available"]
    assert view["form"]["choices"][0]["label"] == "Firmware default"
    assert not candidate.api.read(base + "/enrollment")["qualified"]
    reply = candidate.post(base + "/reads", {"source_id": SOURCE})
    assert reply.json()["code"] == "owner_profile_unqualified"


def test_an_edit_needs_a_fresh_reading_of_the_display(h: OwnerHarness, display: str) -> None:
    for route in ("/previews", "/changes"):
        assert h.post(display + route, edit()).json()["code"] == "owner_read_required"
    read(h, display)
    view = h.api.read(display)
    assert view["reading"]["value"] == 600 and h.api.read(h.base)["snapshot"] is None
    assert view["reading"]["text"] == "10 minutes"
    preview = h.post(display + "/previews", edit(0)).json()
    assert (preview["before"], preview["after"]) == (600, 0)
    assert preview["after_text"] == "Firmware default (10 minutes)"
    for value, status, code in [
        (edit(600), 422, "display_timeout_unchanged"),
        (edit(2_147_484), 422, "invalid_display_timeout"),
        (edit(-1), 422, "invalid_request"),
        (edit("45"), 422, "invalid_display_timeout"),
        (edit(45.5), 422, "invalid_request"),
        (edit(revision="old"), 409, "owner_revision_conflict"),
    ]:
        reply = h.post(display + "/previews", value)
        assert (reply.status_code, reply.json()["code"]) == (status, code), reply.text
    observer = h.api.credential("observe:read")
    assert h.api.get(display, observer).status_code == 403
    admin = h.api.credential("admin")
    assert h.post(display + "/changes", edit(), auth=admin).status_code == 403


def test_always_on_counts_as_kept_when_the_radio_shortens_it(h: OwnerHarness, display: str) -> None:
    shortened, always = 2_147_483, 4_294_967_295
    read(h, display)
    id = h.post(display + "/changes", edit(always)).json()["id"]
    args = (h.profile, h.generation, h.epoch)
    assert claim(h) and h.store.advance(id, *args, "reading")
    assert h.store.advance(id, *args, "writing")
    assert h.store.advance(id, *args, "restarting", SENT)
    reconnect(h)
    wait(h, id, 30)
    assert (job := claim(h)) and job.id == id
    args = (h.profile, h.generation, h.epoch)
    h.store.finish(id, *args, "verified", None, shortened, "second")
    assert h.api.read("/management/operations/" + id)["state"] == "verified"
    assert h.api.read(display)["reading"]["value"] == shortened
    # Choosing it again would only restart the radio.
    again = h.post(display + "/previews", edit(always, "second"))
    assert again.json()["code"] == "display_timeout_unchanged"


def test_only_a_later_connection_verifies_the_change(h: OwnerHarness, display: str) -> None:
    read(h, display)
    id = send(h, display)
    receipt = "/management/operations/" + id
    assert h.api.read(receipt)["state"] == "restarting"
    assert h.post(receipt + "/cancel").json()["code"] == "owner_operation_started"
    # The same connection may still talk to the radio from before its restart.
    wait(h, id, 30)
    assert claim(h) is None
    reconnect(h)
    wait(h, id, 5)
    assert claim(h) is None
    wait(h, id, 30)
    with h.api.database.session() as session:
        health = session.get_one(SourceHealthRow, SOURCE)
        health.payload = {**health.payload, "state": "disconnected"}
    assert claim(h) is None and h.api.read(receipt)["state"] == "restarting"
    with h.api.database.session() as session:
        health = session.get_one(SourceHealthRow, SOURCE)
        health.payload = {**health.payload, "state": "connected"}
    assert (job := claim(h)) and (job.id, job.expected_section) == (id, SENT)
    # The connection can break during the check. The next one repeats only the read.
    reconnect(h)
    assert (job := claim(h)) and job.expected_section == SENT
    args = (h.profile, h.generation, h.epoch)
    assert not h.store.advance(id, h.profile, h.generation - 1, h.epoch, "restarting")
    assert h.store.advance(id, *args, "restarting")
    assert not h.store.advance(id, *args, "writing")
    h.store.finish(id, *args, "verified", None, 45, "second")
    saved = h.api.read(receipt)
    assert (saved["state"], saved["reading"]["value"]) == ("verified", 45)
    assert saved["setting"] == "display" and saved["changes"] and saved["snapshot"] is None
    # The check came from the current connection, so the previous value can be restored at once.
    assert h.post(display + "/previews", edit(600, "second")).status_code == 200


@pytest.mark.parametrize("end", ["silence", "revoked", "restored", "different"])
def test_a_change_without_proof_is_never_called_saved(
    h: OwnerHarness, display: str, end: str
) -> None:
    read(h, display)
    id = send(h, display)
    reconnect(h)
    wait(h, id, 30)
    expected = ("unknown", "owner_operation_expired")
    if end == "silence":
        wait(h, id, 181)
        assert claim(h) is None
    elif end == "revoked":
        allow(h, display, False)
        expected = ("unknown", "owner_enrollment_revoked")
    elif end == "restored":
        with h.api.database.session() as session:
            session.get_one(RuntimeState, 1).epoch = uuid4()
        expected = ("unknown", "installation_restored")
    else:
        assert claim(h)
        args = (h.profile, h.generation, h.epoch)
        h.store.finish(id, *args, "rejected", "owner_readback_mismatch", 600, "second")
        expected = ("rejected", "owner_readback_mismatch")
    saved = h.api.read("/management/operations/" + id)
    assert (saved["state"], saved["code"]) == expected
    if end == "different":
        assert saved["reading"]["value"] == 600
    else:
        assert saved["reading"] is None


def test_downgrade_keeps_display_records(h: OwnerHarness, display: str) -> None:
    with pytest.raises(RuntimeError, match="retains records of newer radio settings"):
        downgrade(h.api.database, "20261230_31")
    assert h.api.read(display + "/enrollment")["enrolled"]
