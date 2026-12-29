"""Validate one model reply and resolve its labels within its own conversation."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal, cast

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.outbound import ALIAS_WORDS, Aliases, Catalog, filter_text, require_clean

type PointKind = Literal["overview", "topic", "question"]
MAX_POINTS = 12
MAX_POINT_LENGTH = 600


@dataclass(frozen=True)
class SummaryPoint:
    kind: PointKind
    text: str
    messages: tuple[str, ...]


def _object(value: object, names: set[str]) -> Mapping[str, object]:
    if not isinstance(value, dict) or set(cast(dict[str, object], value)) != names:
        raise AnalysisError("invalid_summary_reply")
    return cast(dict[str, object], value)


def _items(value: object, limit: int) -> Sequence[object]:
    if not isinstance(value, list):
        raise AnalysisError("invalid_summary_reply")
    items = cast(list[object], value)
    if len(items) > limit:
        raise AnalysisError("invalid_summary_reply")
    return items


def summary_points(
    reply: Mapping[str, object],
    message_ids: Sequence[str],
    catalog: Catalog,
    *,
    known_aliases: frozenset[str] | None = None,
) -> tuple[SummaryPoint, ...]:
    """Accept plain text points with evidence from this request only."""
    content = reply.get("content")
    if reply.get("tool_calls") or not isinstance(content, str) or len(content) > 12_000:
        raise AnalysisError("invalid_summary_reply")
    try:
        obj = _object(json.loads(content), {"points"})
    except ValueError, RecursionError:
        raise AnalysisError("invalid_summary_reply") from None
    labels = {f"M{number}": id for number, id in enumerate(message_ids, start=1)}
    points: list[SummaryPoint] = []
    for item in _items(obj["points"], MAX_POINTS):
        point = _object(item, {"kind", "text", "messages"})
        kind, text = point["kind"], point["text"]
        if kind not in ("overview", "topic", "question") or not isinstance(text, str):
            raise AnalysisError("invalid_summary_reply")
        ids: list[str] = []
        for key in _items(point["messages"], len(message_ids)):
            if not isinstance(key, str) or key not in labels:
                raise AnalysisError("invalid_summary_reference")
            ids.append(labels[key])
        if not ids:
            raise AnalysisError("invalid_summary_reference")
        aliases = Aliases(
            {
                (kind, alias): alias
                for kind, prefix in ALIAS_WORDS.items()
                for alias in known_aliases or ()
                if alias.startswith(prefix + "-")
            }
        )
        safe = filter_text(
            text, catalog, aliases, typed=False, new_aliases=known_aliases is None
        ).text
        require_clean((safe,), catalog, aliases)
        if not 1 <= len(safe) <= MAX_POINT_LENGTH:
            raise AnalysisError("invalid_summary_reply")
        points.append(SummaryPoint(kind, safe, tuple(dict.fromkeys(ids))))
    return tuple(points)
