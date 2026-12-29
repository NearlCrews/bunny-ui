"""Default alerts arrive with the first connection, end with their cause, and stay off."""

from collections.abc import Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any
from uuid import uuid4

import pytest
from bunnyui.domain.alerts import Alerts, NewAlert
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.rule_codec import decode_definition, encode_definition
from bunnyui.domain.rule_definition import RuleError
from bunnyui.domain.rule_views import AttentionItem
from bunnyui.domain.sources import MqttSettings, mesh_node_id
from bunnyui.runtime.text_patterns import Re2Patterns
from bunnyui.services.rules import RuleService
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.migrations import migrate
from bunnyui.storage.rule_notices import MAX_OPEN_NOTICES
from bunnyui.storage.rule_tables import RuleRow, RuleRuntimeRow
from bunnyui.storage.source_tables import SourceConfigurationRow
from bunnyui.storage.sources import PostgresSourceRepository
from sqlalchemy import delete, func, select, text, update

from backend.tests.api.owner import OwnerApi, owner_client
from backend.tests.evidence.support import downgrade
from backend.tests.rules.bench import (
    ACTOR,
    BROKER,
    NETWORK,
    RADIO_A,
    RADIO_B,
    RADIO_NODES,
    SENDER,
    SENDER_ID,
    RuleBench,
)
from backend.tests.rules.bench import bench as bench
from backend.tests.rules.support import rule

pytestmark = pytest.mark.integration
BEFORE = "20261227_23"
OWN = RADIO_NODES[RADIO_A]
# A rule that transmits, as someone could leave it in the draft of an alert.
PROBE = rule()


def node_id(radio: int) -> str:
    return mesh_node_id(NETWORK, radio)


def key() -> str:
    return str(uuid4())


@dataclass
class Alerted:
    """A bench whose network has just received its first connection."""

    bench: RuleBench
    sources: PostgresSourceRepository

    def alerts(self) -> Alerts:
        return self.bench.rules.alerts()

    def names(self) -> dict[str, str]:
        return {item.name: item.status for item in self.alerts().items}

    def rows(self) -> dict[str | None, RuleRow]:
        with self.bench.session() as session:
            return {row.alert: row for row in session.scalars(select(RuleRow))}

    def switch(self, kind: str, method: str) -> None:
        row = self.rows()[kind]
        checked: dict[str, Any] = {"checked": True} if method in {"enable", "resume"} else {}
        getattr(self.bench.rules, method)(row.id, row.revision, ACTOR, key(), **checked)

    def notices(self) -> list[tuple[str, str | None]]:
        return [(item.title, item.node_name or item.source_name) for item in self.items()]

    def items(self) -> tuple[AttentionItem, ...]:
        return self.bench.rules.attention().items

    def outage(self, seconds: int, *down: str) -> None:
        for _ in range(0, seconds, 30):
            self.bench.clock.advance(30)
            self.bench.report(*({RADIO_A, RADIO_B, BROKER} - set(down)))
            self.bench.report(*down, state="network_error")
            self.bench.step()


def connect(sources: PostgresSourceRepository, network_id: str, node: int, **changes: Any) -> str:
    source_id = "source-" + uuid4().hex
    settings = DirectSettings(
        "Harbor Light", network_id, "tcp", f"radio-{node}.invalid", f"!{node:08x}"
    )
    sources.save_direct_source(replace(settings, **changes), ACTOR, source_id, None, key())
    return source_id


def move(bench: RuleBench, network_id: str) -> None:
    """Put every source of the bench into one network, without the path of a person."""
    bench.edit(
        lambda session: session.execute(
            update(SourceConfigurationRow).values(network_id=network_id, revision=1)
        )
    )


@pytest.fixture
def alerted(bench: RuleBench) -> Iterator[Alerted]:
    """Let the bench's own sources join through the path that a person uses."""
    sources = PostgresSourceRepository(bench.database)
    with bench.session() as session:
        settings = dict(session.get_one(SourceConfigurationRow, RADIO_A).settings)
    other = sources.create_network("Another mesh", ACTOR, key())
    move(bench, other.id)
    # The bench gives its radios one address, which two connections cannot share.
    settings["endpoint"] = "harbor.invalid"
    sources.save_direct_source(DirectSettings(**settings), ACTOR, RADIO_A, 1, key())
    move(bench, NETWORK)
    # The engine first looks at what is there, and reports only what changes after that.
    bench.run_for(30)
    yield Alerted(bench, sources)


def test_the_first_connection_adds_three_alerts_once(alerted: Alerted) -> None:
    assert alerted.names() == {
        "A battery runs low": "enabled",
        "A radio goes quiet": "enabled",
        "Your radio disconnects": "enabled",
    }
    assert [item.detail for item in alerted.alerts().items] == [
        "Below 20%",
        "No word for 6 hours",
        "Fictional broker, Fictional radio-a, and 1 more",
    ]
    assert not alerted.alerts().offer
    # Neither a second radio nor a change of the first one adds another set.
    connect(alerted.sources, NETWORK, 0x0A000009)
    assert len(alerted.rows()) == 3
    with alerted.bench.session() as session:
        audit = session.scalars(
            select(AuditRow.result).where(AuditRow.action == "alert.default")
        ).all()
    assert audit == ["enabled"] * 3


def test_each_kind_of_network_gets_the_alerts_that_suit_it(alerted: Alerted) -> None:
    mesh = alerted.sources.create_network("Second mesh", ACTOR, key())
    core = alerted.sources.create_network("Core mesh", ACTOR, key(), protocol="meshcore")
    alerted.sources.save_source(
        MqttSettings("Town server", mesh.id, "broker.invalid", ("town/#",)),
        None,
        ACTOR,
        "source-town",
        None,
        key(),
        None,
    )
    alerted.sources.save_meshcore_source(
        MeshCoreSettings("Core radio", core.id, "companion", "tcp", "core.invalid", "ab" * 32),
        ACTOR,
        "source-core",
        None,
        key(),
    )
    added = [
        (item.network_name, item.name)
        for item in alerted.alerts().items
        if item.network_name != "Fictional mesh"
    ]
    assert added == [
        ("Second mesh", "A battery runs low"),
        ("Second mesh", "A radio goes quiet"),
        ("Second mesh", "A connection is lost"),
        ("Core mesh", "Your radio disconnects"),
    ]


def test_an_alert_that_was_turned_off_stays_off(alerted: Alerted) -> None:
    alerted.switch("battery", "pause")
    alerted.switch("quiet", "disable")
    alerted.bench.rules.delete(
        alerted.rows()["quiet"].id, alerted.rows()["quiet"].revision, ACTOR, key()
    )
    # Neither another connection nor a restart of the engine brings one back.
    connect(alerted.sources, NETWORK, 0x0A000009)
    alerted.bench.run_for(60)
    assert alerted.names() == {"A battery runs low": "paused", "Your radio disconnects": "enabled"}
    # Another network follows the same choice.
    mesh = alerted.sources.create_network("Second mesh", ACTOR, key())
    connect(alerted.sources, mesh.id, 0x0A00000A)
    second = {
        item.name: item.status
        for item in alerted.alerts().items
        if item.network_name == "Second mesh"
    }
    assert second == {
        "A battery runs low": "disabled",
        "A radio goes quiet": "disabled",
        "Your radio disconnects": "enabled",
    }


def test_the_battery_alert_covers_own_and_watched_radios_and_ends(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.introduce(OWN)
    other = SENDER + 7
    bench.introduce(other)
    bench.set_node(SENDER_ID, watched=True)
    # A connected radio reports its own battery without a packet over the air.
    bench.measure(0.12, sender=OWN, name="battery_level", ingest_class="local_report")
    for sender in (SENDER, other):
        bench.measure(0.12, sender=sender, name="battery_level")
    bench.run_for(60)
    assert sorted(alerted.notices()) == [
        ("Battery is low", "Node a000001"),
        ("Battery is low", "Node b000001"),
    ]
    # A little more charge is not the end, and the notice does not repeat.
    bench.measure(0.25, name="battery_level")
    bench.run_for(60)
    assert len(alerted.notices()) == 2
    bench.measure(0.6, name="battery_level")
    bench.run_for(60)
    assert alerted.notices() == [("Battery is low", "Node a000001")]
    assert bench.count(CommandRow) == 0


def test_a_battery_that_is_already_low_is_reported(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.set_node(SENDER_ID, watched=True)
    bench.measure(0.12, name="battery_level")
    bench.run_for(60)
    assert len(alerted.notices()) == 1
    # Off and on again keeps the news, because the battery is still low.
    alerted.switch("battery", "pause")
    assert alerted.notices() == []
    alerted.switch("battery", "resume")
    bench.run_for(60)
    assert alerted.notices() == [("Battery is low", "Node b000001")]


def test_a_radio_with_a_disabled_connection_is_watched_like_others(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.introduce(OWN, source_id=RADIO_B)
    bench.set_node(node_id(OWN), watched=True)
    (source,) = [item for item in alerted.sources.direct_sources() if item.id == RADIO_A]
    alerted.sources.save_direct_source(
        replace(source.settings, enabled=False), ACTOR, RADIO_A, source.revision, key()
    )
    bench.run_for(6 * 3600 + 120, every=60)
    assert alerted.notices() == [("Not heard for 6 hours", "Node a000001")]


def test_a_summary_stays_until_its_radios_recover(alerted: Alerted) -> None:
    bench = alerted.bench
    radios = [SENDER + number for number in range(MAX_OPEN_NOTICES + 2)]
    bench.introduce(*radios)
    for radio in radios:
        bench.set_node(node_id(radio), watched=True)
        bench.measure(0.12, sender=radio, name="battery_level")
    bench.run_for(90)
    named = {item.node_id for item in alerted.items() if item.node_id is not None}
    assert len(named) == MAX_OPEN_NOTICES and len(alerted.items()) == MAX_OPEN_NOTICES + 1
    rest = [radio for radio in radios if node_id(radio) not in named]
    for radio in radios:
        if radio not in rest:
            bench.measure(0.6, sender=radio, name="battery_level")
    bench.run_for(60)
    # Two radios are still low, and only the summary covers them.
    assert alerted.notices() == [("Battery is low", None)]
    for radio, left in zip(rest, (1, 0), strict=True):
        bench.measure(0.6, sender=radio, name="battery_level")
        bench.run_for(60)
        assert len(alerted.notices()) == left


def test_a_summary_covers_every_radio_of_a_busy_hour(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.rules.add_alert(NewAlert("any", "battery"), ACTOR, key())
    bench.run_for(30)
    radios = [SENDER + number for number in range(70)]
    for radio in radios:
        bench.measure(0.12, sender=radio, name="battery_level")
    bench.run_for(150)
    # The history of one hour ends before the last radios, and their problem does not.
    named = {item.node_id for item in alerted.items()}
    assert len(named) == MAX_OPEN_NOTICES + 1
    waiting = [radio for radio in radios if node_id(radio) not in named]
    for radio in radios:
        if radio != waiting[-1]:
            bench.measure(0.6, sender=radio, name="battery_level")
    bench.run_for(60)
    assert alerted.notices() == [("Battery is low", None)]
    bench.measure(0.6, sender=waiting[-1], name="battery_level")
    bench.run_for(60)
    assert alerted.notices() == []


def test_the_quiet_alert_covers_watched_radios_and_ends(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.introduce(OWN)
    bench.introduce(SENDER + 7)
    bench.set_node(SENDER_ID, watched=True)
    bench.run_for(6 * 3600 + 120, every=60)
    assert alerted.notices() == [("Not heard for 6 hours", "Node b000001")]
    bench.introduce(SENDER)
    bench.run_for(60)
    assert alerted.notices() == []


def test_one_lost_connection_is_one_alert(alerted: Alerted) -> None:
    alerted.outage(540, RADIO_A)
    # A short interruption is no news, and no second list reports it.
    assert alerted.notices() == []
    alerted.outage(120, RADIO_A)
    assert alerted.notices() == [("Disconnected", "Fictional radio-a")]
    (item,) = alerted.items()
    assert item.source_id == RADIO_A and item.rule_name == "Your radio disconnects"
    alerted.bench.run_for(60)
    assert alerted.notices() == []
    # The next outage is news again, and a dismissed one is not.
    alerted.outage(690, RADIO_A)
    (item,) = alerted.items()
    alerted.bench.rules.acknowledge(item.id, ACTOR, key())
    alerted.outage(690, RADIO_A)
    assert alerted.notices() == []


def test_a_connection_that_was_already_down_is_reported(alerted: Alerted) -> None:
    alerted.switch("connection", "disable")
    alerted.outage(60, RADIO_B)
    alerted.switch("connection", "enable")
    alerted.outage(690, RADIO_B)
    assert alerted.notices() == [("Disconnected", "Fictional radio-b")]


def test_the_connection_alert_can_be_turned_off_where_it_appears(alerted: Alerted) -> None:
    alerted.outage(690, RADIO_A)
    assert len(alerted.notices()) == 1
    alerted.switch("connection", "pause")
    assert alerted.notices() == []
    alerted.outage(690, RADIO_A)
    assert alerted.notices() == []
    # Without the alert, the lost connection is a problem that the list names by itself.
    row = alerted.rows()["connection"]
    alerted.bench.edit(lambda session: session.execute(delete(RuleRow).where(RuleRow.id == row.id)))
    assert alerted.notices() == [("Not connected", "Fictional radio-a")]


def test_a_lost_connection_stays_visible_while_the_clock_is_held(alerted: Alerted) -> None:
    def hold(at: datetime | None) -> list[tuple[str, str | None]]:
        alerted.bench.edit(
            lambda session: session.execute(update(RuleRuntimeRow).values(clock_paused_at=at))
        )
        return alerted.notices()

    alerted.outage(60, RADIO_A)
    assert alerted.notices() == []
    assert hold(alerted.bench.clock.now) == [("Not connected", "Fictional radio-a")]
    # An outage that the alert already shows stays one entry.
    hold(None)
    alerted.outage(630, RADIO_A)
    assert hold(alerted.bench.clock.now) == [("Disconnected", "Fictional radio-a")]
    # Someone who turned the alert off does not read about it here either.
    alerted.switch("connection", "pause")
    assert alerted.notices() == []


def test_a_source_that_is_switched_off_ends_its_alert(alerted: Alerted) -> None:
    alerted.outage(690, RADIO_A)
    assert len(alerted.notices()) == 1
    (source,) = [item for item in alerted.sources.direct_sources() if item.id == RADIO_A]
    alerted.sources.save_direct_source(
        replace(source.settings, enabled=False), ACTOR, RADIO_A, source.revision, key()
    )
    alerted.outage(60, RADIO_A)
    assert alerted.notices() == []


def test_a_person_adds_an_alert_and_never_a_copy(alerted: Alerted) -> None:
    rules = alerted.bench.rules
    added = rules.add_alert(NewAlert("one", "quiet", SENDER_ID), ACTOR, key())
    assert [(item.name, item.detail, item.status) for item in added.items][-1] == (
        "Node b000001 goes quiet",
        "No word for 6 hours",
        "enabled",
    )
    # The same choice turns the existing alert on again.
    row = alerted.rows()[None]
    rules.pause(row.id, row.revision, ACTOR, key())
    again = rules.add_alert(NewAlert("one", "quiet", SENDER_ID), ACTOR, key())
    assert len(again.items) == 4 and again.items[-1].status == "enabled"
    alerted.switch("battery", "disable")
    battery = rules.add_alert(NewAlert("mine", "battery"), ACTOR, key())
    assert len(battery.items) == 4 and alerted.names()["A battery runs low"] == "enabled"


def test_a_paused_alert_runs_again_as_it_was(alerted: Alerted) -> None:
    rules = alerted.bench.rules
    alerted.switch("battery", "pause")
    row = alerted.rows()["battery"]
    rules.save(row.id, row.revision, decode_definition(PROBE), ACTOR, key())
    rules.add_alert(NewAlert("mine", "battery"), ACTOR, key())
    before, row = row, alerted.rows()["battery"]
    assert row.revision == before.revision + 2
    # The request that waits in the editor does not start without its own check.
    assert (row.status, row.active_version, row.latest_version) == ("enabled", 1, 1)
    assert row.draft == encode_definition(decode_definition(PROBE))


def test_an_alert_with_a_problem_is_not_turned_on(alerted: Alerted) -> None:
    rules = alerted.bench.rules
    alerted.switch("battery", "disable")
    row = alerted.rows()["battery"]
    draft = decode_definition(row.draft)
    broken = replace(draft, policy=replace(draft.policy, cooldown_seconds=-1))
    rules.save(row.id, row.revision, broken, ACTOR, key())
    with pytest.raises(RuleError, match="rule_not_valid"):
        rules.add_alert(NewAlert("mine", "battery"), ACTOR, key())
    assert alerted.rows()["battery"].status == "disabled"


def test_a_repeated_request_adds_one_alert(alerted: Alerted) -> None:
    request = key()
    for _ in range(2):
        alerted.bench.rules.add_alert(NewAlert("any", "first_heard"), ACTOR, request)
    assert len(alerted.alerts().items) == 4


def test_a_message_alert_needs_a_radio_and_keeps_no_text(alerted: Alerted) -> None:
    bench = alerted.bench
    bench.rules.add_alert(NewAlert("one", "message", SENDER_ID), ACTOR, key())
    bench.observe(text="a private sentence")
    bench.settle()
    assert alerted.notices() == [("Sent a message", "Node b000001")]
    assert bench.stored_text() == 0
    bench.edit(
        lambda session: session.execute(
            delete(SourceConfigurationRow).where(SourceConfigurationRow.kind == "direct")
        )
    )
    with pytest.raises(RuleError, match="alert_needs_radio"):
        bench.rules.add_alert(NewAlert("any", "message"), ACTOR, key())


def test_an_alert_needs_a_known_radio_and_a_connection(alerted: Alerted) -> None:
    rules = alerted.bench.rules
    with pytest.raises(RuleError, match="alert_radio_unknown"):
        rules.add_alert(NewAlert("one", "quiet", "missing"), ACTOR, key())
    alerted.bench.edit(lambda session: session.execute(delete(SourceConfigurationRow)))
    with pytest.raises(RuleError, match="alert_needs_connection"):
        rules.add_alert(NewAlert("any", "quiet"), ACTOR, key())


# The upgrade


def upgraded(bench: RuleBench) -> Alerted:
    downgrade(bench.database, BEFORE)
    migrate(bench.database)
    assert bench.database.schema_ready()
    return Alerted(bench, PostgresSourceRepository(bench.database))


def test_an_upgrade_adds_the_alerts_switched_off_with_one_offer(bench: RuleBench) -> None:
    after = upgraded(bench)
    assert set(after.names().values()) == {"disabled"} and len(after.names()) == 3
    assert after.alerts().offer and bench.rules.attention().alerts_offer
    # The migration writes the same rules as this release does.
    stored = {kind: row.draft for kind, row in after.rows().items()}
    bench.edit(lambda session: session.execute(delete(RuleRow)))
    network = after.sources.create_network("Second mesh", ACTOR, key())
    connect(after.sources, network.id, 0x0A00000A)
    fresh = {kind: row.draft for kind, row in after.rows().items()}
    for kind, draft in stored.items():
        fresh[kind]["scope"]["network_id"] = NETWORK
        assert draft == fresh[kind]
    assert set(after.names().values()) == {"disabled"}


def test_the_offer_turns_them_on_or_leaves_them_off(bench: RuleBench) -> None:
    after = upgraded(bench)
    # A lost connection stays visible until someone answers.
    after.outage(60, RADIO_A)
    lost = [("Not connected", "Fictional radio-a")]
    assert after.notices() == lost
    bench.rules.answer_offer(False, ACTOR, key())
    assert set(after.names().values()) == {"disabled"} and not after.alerts().offer
    # Leaving the alerts off hides no problem that the list named before.
    assert after.notices() == lost
    again = upgraded(bench)
    request = key()
    for _ in range(2):
        bench.rules.answer_offer(True, ACTOR, request)
    assert set(again.names().values()) == {"enabled"} and not again.alerts().offer
    assert not bench.rules.attention().alerts_offer
    # Nobody can answer again, so a later choice stays.
    again.switch("battery", "disable")
    with pytest.raises(RuleError, match="alerts_already_answered"):
        bench.rules.answer_offer(True, ACTOR, key())
    assert again.rows()["battery"].status == "disabled"


def test_the_accepted_alerts_run_and_never_transmit(bench: RuleBench) -> None:
    after = upgraded(bench)
    bench.rules.answer_offer(True, ACTOR, key())
    bench.run_for(30)
    bench.introduce(OWN)
    for sender in (OWN, SENDER):
        bench.measure(0.12, sender=sender, name="battery_level")
    after.outage(690, RADIO_A)
    assert sorted(after.notices()) == [
        ("Battery is low", "Node a000001"),
        ("Disconnected", "Fictional radio-a"),
    ]
    assert bench.count(CommandRow) == 0


def test_the_offer_starts_only_what_nobody_touched(bench: RuleBench) -> None:
    after = upgraded(bench)
    row = after.rows()["battery"]
    bench.rules.save(row.id, row.revision, decode_definition(PROBE), ACTOR, key())
    row = after.rows()["quiet"]
    bench.rules.delete(row.id, row.revision, ACTOR, key())
    bench.rules.answer_offer(True, ACTOR, key())
    assert {kind: row.status for kind, row in after.rows().items()} == {
        "battery": "disabled",
        "connection": "enabled",
    }
    # A later network gets what nobody turned off.
    mesh = after.sources.create_network("Second mesh", ACTOR, key())
    connect(after.sources, mesh.id, 0x0A00000A)
    second = {
        item.name: item.status
        for item in after.alerts().items
        if item.network_name == "Second mesh"
    }
    assert second == {
        "A battery runs low": "enabled",
        "A radio goes quiet": "disabled",
        "Your radio disconnects": "enabled",
    }


def test_one_switch_does_not_answer_the_offer(bench: RuleBench) -> None:
    after = upgraded(bench)
    after.outage(60, RADIO_A)
    after.switch("battery", "enable")
    # The connection alert is still off, and nobody decided that.
    assert after.alerts().offer
    assert after.notices() == [("Not connected", "Fictional radio-a")]
    after.switch("quiet", "enable")
    row = after.rows()["connection"]
    bench.rules.save(row.id, row.revision, decode_definition(row.draft), ACTOR, key())
    # A changed alert has its own switch, so nothing is left to offer.
    assert not after.alerts().offer


def test_a_full_list_of_rules_gets_no_offer(bench: RuleBench) -> None:
    downgrade(bench.database, BEFORE)
    bench.edit(
        lambda session: session.execute(
            text(
                "INSERT INTO rule (id, revision, origin, draft, status, latest_version, "
                "reads_text, unmatched, window_runs, created_at, updated_at, updated_by) "
                "SELECT 'rule-' || n, 1, 'custom', '{}', 'disabled', 0, false, 0, 0, "
                "now(), now(), 'system' FROM generate_series(1, 98) AS n"
            )
        )
    )
    migrate(bench.database)
    with bench.session() as session:
        assert session.scalar(select(func.count()).select_from(RuleRow)) == 98
        assert not session.get_one(RuleRuntimeRow, 1).alerts_offer


def test_an_empty_installation_gets_no_offer(bench: RuleBench) -> None:
    bench.edit(lambda session: session.execute(delete(SourceConfigurationRow)))
    after = upgraded(bench)
    assert after.alerts() == Alerts((), offer=False, messages=False)


def test_an_alert_that_was_used_prevents_the_downgrade(alerted: Alerted) -> None:
    with pytest.raises(RuntimeError, match="alerts that were used"):
        downgrade(alerted.bench.database, BEFORE)
    assert alerted.bench.database.schema_ready()
    for kind in ("battery", "quiet", "connection"):
        # Even one alert prevents it. The next upgrade would add that alert a second time.
        with pytest.raises(RuntimeError, match="alerts that were used"):
            downgrade(alerted.bench.database, BEFORE)
        alerted.switch(kind, "disable")
        row = alerted.rows()[kind]
        alerted.bench.rules.delete(row.id, row.revision, ACTOR, key())
    after = upgraded(alerted.bench)
    assert len(after.names()) == 3


# The interface


@pytest.fixture
def api(alerted: Alerted) -> Iterator[OwnerApi]:
    service = RuleService(alerted.bench.rules, Re2Patterns())
    with owner_client(alerted.bench.database, rule_service=service) as client:
        yield OwnerApi(client)


def test_the_routes_need_the_rule_permission(api: OwnerApi) -> None:
    listed = api.call("GET", "/alerts")
    assert listed.status_code == 200 and len(listed.json()["items"]) == 3
    choice = {"radios": "any", "event": "first_heard"}
    assert api.call("POST", "/alerts", choice).status_code == 201
    # Nothing is offered to a new installation.
    offer = api.call("POST", "/alerts/offer", {"accept": False})
    assert (offer.status_code, offer.json()["code"]) == (409, "alerts_already_answered")
    wrong = api.call("POST", "/alerts", {"radios": "mine", "event": "first_heard"})
    assert (wrong.status_code, wrong.json()["code"]) == (422, "invalid_alert")
    reader = api.credential("observe:read")
    for method, path, value in (
        ("GET", "/alerts", None),
        ("POST", "/alerts", choice),
        ("POST", "/alerts/offer", {"accept": True}),
    ):
        assert api.call(method, path, value, reader).status_code == 403
    assert api.call("GET", "/attention", headers=reader).json()["alerts_offer"] is False
    assert api.call("POST", "/alerts", choice, api.credential("rules:manage")).status_code == 201


def test_a_default_alert_is_an_ordinary_rule(api: OwnerApi, alerted: Alerted) -> None:
    rules = api.call("GET", "/rules").json()
    assert {item["name"] for item in rules} == set(alerted.names())
    assert not any(item["transmits"] for item in rules)
    for item in rules:
        detail = api.call("GET", f"/rules/{item['id']}").json()
        assert detail["check"]["issues"] == [] and detail["check"]["permissions"] == []
        path, revision = f"/rules/{item['id']}", item["revision"]
        assert api.call("POST", f"{path}/pause", {"revision": revision}).status_code == 200
        assert api.call("POST", f"{path}/resume", {"revision": revision + 1}).status_code == 200
