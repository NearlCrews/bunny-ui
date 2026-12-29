"""A scripted model for the authored replay. It needs no key, no network, and no money.

It answers from the evidence in the request, like a real model must. Its answers therefore
pass the same checks, and every screen can be used and tested without a provider.
"""

import json
import re
from collections.abc import Iterator
from typing import Any, cast

from bunnyui.domain.analysis_runs import KeyState, KeyStatus, Reply

# The one request of the demonstration that drafts a rule.
_DRAFT_REQUEST = re.compile(r"alert me when a node (?:goes|is) silent[.!]?", re.IGNORECASE)


class ScriptedModel:
    def send(self, payload: str) -> Reply:
        request = json.loads(payload)
        messages = cast(list[dict[str, Any]], request["messages"])
        asked = next(
            json.loads(item["content"])
            for item in reversed(messages)
            if item["role"] == "user" and item["content"].startswith("{")
        )
        if messages[-1]["role"] == "user" and messages[-1]["content"].startswith("{"):
            period = {"since": None, "until": None, "node": None}
            calls = [
                ("compare_periods", {**period, "earlier_since": None, "earlier_until": None}),
                ("get_change_events", period),
            ]
        else:
            results = [
                *asked["overview"],
                *(json.loads(item["content"]) for item in messages if item["role"] == "tool"),
            ]
            calls = [("submit_answer", _answer(asked["question"], results))]
        listed = [
            {
                "id": f"scripted-{index}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
            for index, (name, arguments) in enumerate(calls)
        ]
        return Reply(
            {"tool_calls": listed}, 0, len(payload) // 4, 200, request["model"], "Scripted replay"
        )

    def key_status(self) -> KeyStatus:
        return KeyStatus(KeyState.MISSING)


def _facts(results: list[dict[str, Any]], metric: str) -> Iterator[dict[str, Any]]:
    for result in results:
        yield from (item for item in result.get("facts", ()) if item["metric"] == metric)


def _answer(question: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    nodes = next(_facts(results, "Radios heard"))
    packets = next(_facts(results, "Packets"))
    findings: list[dict[str, Any]] = []
    for item in list(_facts(results, "Change of the median SNR"))[:2]:
        about, word = item["about"], "rose" if item["value"] > 0 else "fell"
        if not item["value"]:
            continue
        findings.append(
            {
                "kind": "observed",
                "text": (
                    f"The median SNR from {about['transmitter']} to {about['receiver']} "
                    f"{word} by [[{item['id']}]]."
                ),
                "evidence": [item["id"]],
                "limits": "SNR exists only for packets that arrived.",
                "would_help": "",
            }
        )
    events = [event for result in results for event in result.get("events", ())]
    settings = next((item for item in events if item["event"] == "settings_changed"), None)
    if settings is not None:
        findings.append(
            {
                "kind": "hypothesis",
                "text": f"The settings change at [[{settings['id']}.time]] may explain a part.",
                "evidence": [settings["id"]],
                "limits": "Another change at the same time could explain it too.",
                "would_help": "A period with the earlier settings.",
            }
        )
    wants_rule = _DRAFT_REQUEST.fullmatch(question.strip()) is not None
    return {
        "summary": (
            f"Radios heard in this period: [[{nodes['id']}]]. Packets: [[{packets['id']}]]."
        ),
        "evidence": [nodes["id"], packets["id"]],
        "findings": findings,
        "cannot_conclude": "This evidence does not show why a node was not heard.",
        "next_steps": ["Compare the same hours of another day."],
        "rule_template": "silent-node" if wants_rule else None,
        "rule_node": None,
    }
