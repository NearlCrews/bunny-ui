"""What the default alerts and a person's own alerts do, without a database."""

import pytest
from bunnyui.domain.alerts import (
    DEFAULT_KINDS,
    AlertEvent,
    AlertKind,
    AlertRadios,
    NewAlert,
    alert_definition,
    alert_detail,
    check_new_alert,
    default_alert,
    default_kinds,
    is_alert,
    same_alert,
)
from bunnyui.domain.rule_checks import check_definition
from bunnyui.domain.rule_codec import decode_definition, encode_definition
from bunnyui.domain.rule_conditions import evaluate
from bunnyui.domain.rule_definition import RuleError, required_permissions

from backend.tests.rules.support import NOW, node, rule, tick

CHOICES: tuple[tuple[AlertRadios, AlertEvent], ...] = (
    ("mine", "battery"),
    ("mine", "quiet"),
    ("mine", "message"),
    ("any", "battery"),
    ("any", "quiet"),
    ("any", "first_heard"),
    ("any", "message"),
    ("one", "battery"),
    ("one", "quiet"),
    ("one", "message"),
)


def chosen(radios: AlertRadios, event: AlertEvent) -> NewAlert:
    return NewAlert(radios, event, "node-1" if radios == "one" else None)


@pytest.mark.parametrize(("radios", "event"), CHOICES)
def test_every_choice_is_a_valid_rule_that_only_notifies(
    radios: AlertRadios, event: AlertEvent
) -> None:
    alert = chosen(radios, event)
    check_new_alert(alert)
    definition = alert_definition(alert, "network-1", "Harbor Light")
    assert check_definition(definition, lambda _: None) == ()
    assert decode_definition(encode_definition(definition)) == definition
    assert is_alert(definition) and not definition.transmits and not definition.reads_text
    assert required_permissions(definition) == frozenset()
    assert ("Harbor Light" in definition.name) == (radios == "one")


@pytest.mark.parametrize("kind", DEFAULT_KINDS)
def test_a_default_alert_never_transmits(kind: AlertKind) -> None:
    definition = default_alert(kind, "network-1")
    assert check_definition(definition, lambda _: None) == ()
    assert is_alert(definition) and not definition.transmits
    assert required_permissions(definition) == frozenset()


@pytest.mark.parametrize(
    "alert",
    [
        NewAlert("mine", "first_heard"),
        NewAlert("one", "first_heard", "node-1"),
        NewAlert("one", "battery"),
        NewAlert("any", "battery", "node-1"),
    ],
)
def test_a_choice_that_cannot_work_is_refused(alert: NewAlert) -> None:
    with pytest.raises(RuleError, match="invalid_alert"):
        check_new_alert(alert)


def test_a_radio_cannot_put_hidden_characters_into_a_name() -> None:
    alert = NewAlert("one", "battery", "node-1")
    hostile = alert_definition(alert, "network-1", "\u202eA\nB\u200b" + "x" * 300)
    assert hostile.name.startswith("ABx") and len(hostile.name) <= 80
    assert check_definition(hostile, lambda _: None) == ()
    assert alert_definition(alert, "network-1", "\u200b").name == "This radio runs low on battery"


def test_only_the_connection_alert_suits_a_meshcore_network() -> None:
    assert default_kinds("meshtastic") == DEFAULT_KINDS
    assert default_kinds("meshcore") == ("connection",)


def test_the_detail_says_when_the_alert_comes() -> None:
    def detail(kind: AlertKind, *names: str) -> str | None:
        return alert_detail(default_alert(kind, "network-1"), names)

    assert detail("battery") == "Below 20%"
    assert detail("quiet") == "No word for 6 hours"
    assert detail("connection") is None
    assert detail("connection", "Harbor Light") == "Harbor Light"
    assert detail("connection", "A", "B") == "A and B"
    assert detail("connection", "A", "B", "C", "D") == "A, B, and 2 more"
    day = decode_definition(
        rule(
            trigger={"kind": "freshness", "change": "returned", "after_seconds": 172_800},
            actions=[{"kind": "notify", "title": "Back", "severity": "info"}],
        )
    )
    assert alert_detail(day, ()) == "Back after 2 days"


def test_two_alerts_are_equal_when_they_do_the_same() -> None:
    battery = default_alert("battery", "network-1")
    assert same_alert(battery, alert_definition(NewAlert("mine", "battery"), "network-1"))
    assert not same_alert(battery, alert_definition(NewAlert("any", "battery"), "network-1"))
    assert not same_alert(battery, default_alert("battery", "network-2"))


@pytest.mark.parametrize(
    ("own", "watched", "battery", "quiet"),
    [
        (True, False, True, False),
        (False, True, True, True),
        (True, True, True, False),
        (False, False, False, False),
    ],
)
def test_the_defaults_cover_own_and_watched_radios_only(
    own: bool, watched: bool, battery: bool, quiet: bool
) -> None:
    facts = node(own=own, watched=watched)
    expected: dict[AlertKind, bool] = {"battery": battery, "quiet": quiet}
    for kind, covered in expected.items():
        conditions = default_alert(kind, "network-1").conditions
        result, _ = evaluate(conditions, tick(), facts, NOW, lambda _pattern, _text: False)
        assert result is covered
