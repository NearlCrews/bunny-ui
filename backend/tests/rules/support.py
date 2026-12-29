"""Build small rules, events, and worlds. Every name and value is fictional."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import RuleDefinition
from bunnyui.domain.rule_events import (
    Budgets,
    MessageFacts,
    NodeFacts,
    Reception,
    RuleEvent,
    SourceFacts,
    World,
)
from bunnyui.runtime.text_patterns import Re2Patterns

NOW = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
NETWORK = "network-one"
PATTERNS = Re2Patterns()


def policy(**changes: Any) -> dict[str, Any]:
    return {
        "cooldown_seconds": 0,
        "cooldown_scope": "rule",
        "max_responders": 1,
        "max_targets": 1,
        "max_attempts": 1,
        "retry_delay_seconds": 900,
        "priority": 5,
        "allow_mqtt_input": False,
        **changes,
    }


def request(select: str = "watched", **changes: Any) -> dict[str, Any]:
    target = {
        "select": select,
        "node_ids": changes.pop("node_ids", []),
        "heard_within_seconds": changes.pop("heard_within_seconds", 86_400),
    }
    return {
        "kind": "request",
        "operation": "traceroute",
        "target": target,
        "channel_index": 0,
        "hop_limit": None,
        **changes,
    }


def compare(field: str, operator: str, **values: Any) -> dict[str, Any]:
    return {"kind": "compare", "field": field, "operator": operator, **values}


def rule(**changes: Any) -> dict[str, Any]:
    """Return the JSON form of a valid ping responder, with changes."""
    return {
        "version": 1,
        "name": "Answer a test message",
        "scope": {"network_id": NETWORK, "source_ids": []},
        "trigger": {"kind": "message", "channels": [0]},
        "conditions": {
            "kind": "group",
            "match": "all",
            "items": [compare("message_text", "matches", text="(?i)^(test|ping)")],
        },
        "actions": [{"kind": "tapback", "emoji": "👍"}],
        "policy": policy(cooldown_seconds=60),
        **changes,
    }


def message_rule(name: str = "Answer a test message", **changes: Any) -> dict[str, Any]:
    """Return the ping responder with a changed policy."""
    return rule(name=name, policy=policy(**{"cooldown_seconds": 60, **changes}))


def scheduled(**changes: Any) -> dict[str, Any]:
    """Return the JSON form of a valid periodic traceroute, with changes."""
    return rule(
        **{
            "name": "Trace watched nodes",
            "trigger": {"kind": "interval", "every_seconds": 600},
            "conditions": {"kind": "group", "match": "all", "items": []},
            "actions": [request()],
            "policy": policy(),
            **changes,
        }
    )


def definition(value: dict[str, Any] | None = None) -> RuleDefinition:
    return decode_definition(value or rule())


def reception(source: str = "source-1", **changes: Any) -> Reception:
    values: dict[str, Any] = {
        "channel_index": 0,
        "via_mqtt": False,
        "snr_db": 5.0,
        "hops_away": 1,
        **changes,
    }
    return Reception(source, **values)


def message(
    *receptions: Reception,
    text: str | None = "ping",
    packet_id: int = 100,
    node_id: str = "node-1",
    at: datetime = NOW,
) -> RuleEvent:
    heard = tuple(replace(item, text=text) for item in receptions or (reception(),))
    return RuleEvent(
        "message",
        f"message:{node_id}:{packet_id}",
        NETWORK,
        at,
        node_id=node_id,
        message=MessageFacts(packet_id, heard),
    )


def tick(at: datetime = NOW, kind: str = "interval") -> RuleEvent:
    return RuleEvent(kind, f"{kind}:{at.isoformat()}", NETWORK, at)


def node(index: int = 1, **changes: Any) -> NodeFacts:
    values: dict[str, Any] = {"last_heard_at": NOW - timedelta(minutes=5), **changes}
    return NodeFacts(f"node-{index}", f"Node {index}", f"!{index:08x}", NETWORK, **values)


def source(index: int = 1, **changes: Any) -> SourceFacts:
    values: dict[str, Any] = {
        "hop_limit": 3,
        "channels": (0, 1),
        "modem_preset": "LongFast",
        **changes,
    }
    return SourceFacts(
        f"source-{index}", f"Radio {index}", NETWORK, f"!aaaaaa{index:02x}", **values
    )


def world(
    *, sources: int | tuple[SourceFacts, ...] = 1, nodes: tuple[NodeFacts, ...] = (), **changes: Any
) -> World:
    listed = nodes or (node(),)
    values: dict[str, Any] = {
        "now": NOW,
        "budgets": Budgets(18_000, 36_000),
        "sources": tuple(source(index + 1) for index in range(sources))
        if isinstance(sources, int)
        else sources,
        "nodes": {item.id: item for item in listed},
        "candidates": {0: tuple(item.id for item in listed)},
        **changes,
    }
    return World(**values)
