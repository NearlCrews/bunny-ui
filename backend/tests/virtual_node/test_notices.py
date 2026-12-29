"""A sentence for a person never promises what BunnyUI does not do."""

import pytest
from bunnyui.runtime.virtual_node_notices import known_notice, refusal_notice


@pytest.mark.parametrize("kind", ["set_owner", "set_config", "set_module_config", "set_channel"])
def test_a_change_that_can_be_allowed_says_so(kind: str) -> None:
    assert "An administrator can allow it" in refusal_notice(kind)
    for sentence in (known_notice(kind, limited=True), known_notice(kind, reading=True)):
        assert sentence is not None and "administrator" not in sentence


@pytest.mark.parametrize(
    "kind",
    ["set_security_config", "set_time_only", "remove_by_nodenum", "reboot_seconds",
     "shutdown_seconds", "factory_reset_config", "nodedb_reset"],
)  # fmt: skip
def test_a_change_that_is_never_done_says_so(kind: str) -> None:
    assert "never" in refusal_notice(kind)


@pytest.mark.parametrize("kind", ["set_favorite_node", "remove_favorite_node"])
def test_a_favorite_that_an_app_sets_by_itself_does_not_alarm_a_person(kind: str) -> None:
    for limited in (False, True):
        sentence = known_notice(kind, limited=limited)
        assert sentence is not None and "messages are not affected" in sentence


def test_an_unknown_refusal_names_only_its_code() -> None:
    assert known_notice("fictional_code") is None
    assert refusal_notice("fictional_code") == "BunnyUI refused this request (fictional_code)."


def test_an_app_that_may_only_read_learns_why_nothing_left() -> None:
    assert refusal_notice("app_sending_off") == (
        "Not sent: BunnyUI lets this app read, but not send."
    )
