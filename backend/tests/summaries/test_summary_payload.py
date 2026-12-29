"""A summary request has one conversation, bounded traffic, and filtered text."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_runs import DEFAULT_MODEL, MODELS
from bunnyui.domain.outbound import REMOVED, Catalog, KnownName
from bunnyui.domain.summary_answers import summary_points
from bunnyui.domain.summary_payload import SENDER_MESSAGES, SummaryMessage, conversation_request

WHEN = datetime(2026, 12, 29, 8, tzinfo=UTC)
PROFILE = MODELS[DEFAULT_MODEL]


def test_only_local_aliases_and_safe_fields_leave() -> None:
    names = Catalog(
        [
            KnownName("Fixture Ridge", "node", "ridge"),
            KnownName("Fixture Camp"),
        ]
    )
    prepared = conversation_request(
        PROFILE,
        [
            SummaryMessage(
                "private-message-id",
                "ridge",
                WHEN,
                "Node-9 M7 Fixture Ridge heard Fixture Camp at call.example",
            ),
        ],
        names,
    )
    assert prepared.request is not None
    wire = json.loads(prepared.request.payload)
    assert wire["provider"]["zdr"] and wire["provider"]["data_collection"] == "deny"
    assert "tools" not in wire and "tool_choice" not in wire
    assert prepared.request.messages == ("private-message-id",)
    for private in (
        "Fixture Ridge",
        "Fixture Camp",
        "call.example",
        "Node-9",
        "M7",
        "private-message-id",
    ):
        assert private not in prepared.request.payload
    [message] = json.loads(wire["messages"][1]["content"])["messages"]
    assert message["label"] == "M1" and message["sender"] == "Node-1"
    assert REMOVED in message["text"]


def test_flooding_leaves_room_for_other_senders() -> None:
    messages = [
        SummaryMessage(f"flood-{index}", "sender-one", WHEN + timedelta(seconds=index), "Noise")
        for index in range(1_000)
    ]
    messages.extend(
        [
            SummaryMessage("quiet-one", "sender-two", WHEN, "Is the crossing clear?"),
            SummaryMessage("quiet-two", "sender-three", WHEN, "Water is rising"),
        ]
    )
    prepared = conversation_request(PROFILE, messages, Catalog(()))
    assert prepared.request is not None
    ids = prepared.request.messages
    assert {"quiet-one", "quiet-two"}.issubset(ids)
    flood = [int(id.removeprefix("flood-")) for id in ids if id.startswith("flood-")]
    assert len(flood) == SENDER_MESSAGES
    assert max(flood) - min(flood) > 900
    assert prepared.too_many == 1_000 - SENDER_MESSAGES


def test_reply_labels_only_resolve_to_messages_in_the_current_request() -> None:
    def reply(label: str) -> dict[str, str]:
        return {
            "content": json.dumps(
                {
                    "points": [
                        {
                            "kind": "topic",
                            "text": "See https://example.com/secret",
                            "messages": [label],
                        }
                    ]
                }
            )
        }

    [point] = summary_points(reply("M1"), ("fictional-message",), Catalog(()))
    assert point.messages == ("fictional-message",)
    assert "example.com" not in point.text
    with pytest.raises(AnalysisError, match="invalid_summary_reference"):
        summary_points(reply("M2"), ("fictional-message",), Catalog(()))


def test_reply_preserves_only_aliases_from_its_request() -> None:
    catalog = Catalog([KnownName("Fixture Ridge", "node", "ridge")])
    content = json.dumps(
        {
            "points": [
                {
                    "kind": "overview",
                    "text": "Node-1 heard Fixture Ridge near Node-2.",
                    "messages": ["M1"],
                }
            ]
        }
    )
    [point] = summary_points(
        {"content": content},
        ("message",),
        catalog,
        known_aliases=frozenset({"Node-1"}),
    )
    assert point.text == "Node-1 heard [removed] near [removed]."
