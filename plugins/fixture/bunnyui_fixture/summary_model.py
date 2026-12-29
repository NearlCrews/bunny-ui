"""Answer fictional conversation summaries without opening a connection."""

from json import loads
from typing import Any, cast

from bunnyui.domain.analysis_prompt import encode
from bunnyui.domain.analysis_runs import KeyState, KeyStatus, Reply
from bunnyui.domain.summary_answers import MAX_POINTS


class ScriptedSummaryModel:
    def send(self, payload: str) -> Reply:
        request = cast(dict[str, Any], loads(payload))
        messages = cast(list[dict[str, Any]], request["messages"])
        user = cast(dict[str, Any], loads(messages[-1]["content"]))
        lines = cast(list[dict[str, str]], user["messages"])
        answered = {line.get("reply_to") for line in lines}
        points = [
            {
                "kind": "overview",
                "text": f"Messages in this section: {len(lines)}.",
                "messages": [line["label"] for line in lines],
            }
        ]
        for line in lines:
            if len(points) >= MAX_POINTS:
                break
            if not line["text"].endswith("?") or line["label"] in answered:
                continue
            points.append(
                {
                    "kind": "question",
                    "text": line["text"],
                    "messages": [line["label"]],
                }
            )
        return Reply({"content": encode({"points": points})}, cost=0, model=request["model"])

    def key_status(self) -> KeyStatus:
        return KeyStatus(KeyState.MISSING)
