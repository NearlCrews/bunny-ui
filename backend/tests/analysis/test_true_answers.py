"""True sentences in the style of real models. A check that refuses one of them is wrong.

A refused true answer costs a repair, and the repair often reads worse. The sentences follow the
answers of both offered models to the questions in `evaluation.py`, over the same kinds of meshes.
`test_answer_checks.py` holds more false sentences.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from bunnyui.domain.analysis import (
    METHOD_VERSION,
    AnalysisResult,
    ChangeKind,
    Metric,
    Point,
    Series,
    SourceCoverage,
    Subject,
    Tool,
    Unit,
    WeatherOrigin,
    change,
    fact,
)
from bunnyui.domain.analysis_answers import Answer, check
from bunnyui.domain.analysis_display import parts
from bunnyui.domain.analysis_evidence import Evidence, Item
from bunnyui.domain.outbound import Aliases
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters

from backend.tests.analysis.evaluation import CASES

HOUR = timedelta(hours=1)
START = datetime(2026, 8, 3, tzinfo=UTC)
NOON = START + 36 * HOUR
BEFORE, AFTER = TimeRange(START, START + 24 * HOUR), TimeRange(START + 24 * HOUR, START + 48 * HOUR)
WEEKS = TimeRange(START - 26 * 24 * HOUR, AFTER.until)
FULL = 24 * 3600
ROOF, BARN = Subject(source_id="roof"), Subject(source_id="barn")
RIDGE, VALLEY = Subject(node_id="ridge"), Subject(node_id="valley")
LINK = Subject(source_id="roof", transmitter="ridge", receiver="valley", reporter="valley")
SITE, MESH = Subject(site_id="farm"), Subject()


def weather(product: str, issued: datetime | None = None) -> dict[str, Any]:
    origin = WeatherOrigin("provider", product, "model", "cell", issued, START)
    return {"basis": product, "weather": origin}


def typical(hour: int, packets: float) -> tuple[Any, ...]:
    return Metric.TYPICAL_PACKETS, packets, WEEKS, MESH, {"samples": 10, "slot": f"{hour}:00"}


# Each value that a sentence can name: its metric, its number, its period, and its subject.
FACTS: Mapping[str, tuple[Any, ...]] = {
    "nodes": (Metric.NODES_HEARD, 2, AFTER, MESH, {}),
    "packets": (Metric.LOGICAL_PACKETS, 72, AFTER, MESH, {}),
    "packets before": (Metric.LOGICAL_PACKETS, 48, BEFORE, MESH, {}),
    "receptions": (Metric.RECEPTIONS, 144, AFTER, MESH, {}),
    "copies": (Metric.EXCLUDED_OBSERVATIONS, 5, AFTER, MESH, {}),
    "directions": (Metric.LINK_DIRECTIONS, 1, AFTER, MESH, {}),
    "share": (Metric.COLLECTION_SHARE, 1, AFTER, ROOF, {"samples": FULL, "denominator": FULL}),
    "rate": (Metric.RECEPTION_RATE, 3, AFTER, ROOF, {"samples": 72, "denominator": FULL}),
    "rate before": (Metric.RECEPTION_RATE, 3, BEFORE, ROOF, {"samples": 72, "denominator": FULL}),
    "other rate": (Metric.RECEPTION_RATE, 3, AFTER, BARN, {"samples": 72, "denominator": FULL}),
    "sent": (Metric.LOGICAL_PACKETS, 48, AFTER, RIDGE, {}),
    "sent by the other": (Metric.LOGICAL_PACKETS, 24, AFTER, VALLEY, {}),
    "samples": (Metric.LINK_SAMPLES, 12, AFTER, LINK, {"samples": 12}),
    "snr": (Metric.SNR_MEDIAN, 2, AFTER, LINK, {"samples": 12, "spread": (2.0, 2.0)}),
    "snr before": (Metric.SNR_MEDIAN, 8, BEFORE, LINK, {"samples": 12}),
    "snr change": (Metric.SNR_CHANGE, -6, TimeRange(START, AFTER.until), LINK, {"samples": 24}),
    "replies": (Metric.RESPONSE_RATE, 1 / 3, AFTER, RIDGE, {"samples": 1, "denominator": 3}),
    "modeled": (Metric.PRECIPITATION, 14, AFTER, SITE, weather("reanalysis")),
    "forecast": (Metric.PRECIPITATION, 4, AFTER, SITE, weather("forecast", AFTER.since)),
    "low": (Metric.TEMPERATURE_LOW, 9, AFTER, SITE, weather("reanalysis")),
    "18": typical(18, 6),
    "19": typical(19, 6),
    "20": typical(20, 6),
    "21": typical(21, 1),
    "burst": (
        Metric.PACKETS_IN_HOUR,
        18,
        TimeRange(AFTER.since + 3 * HOUR, AFTER.since + 4 * HOUR),
        MESH,
        {"slot": "03:00"},
    ),
}
EVENTS: Mapping[str, tuple[Any, ...]] = {
    "move": (ChangeKind.NODE_MOVED, AFTER.since, RIDGE, {"amount": 5.0, "unit": Unit.KILOMETERS}),
    "settings": (
        ChangeKind.SETTINGS_CHANGED,
        AFTER.since,
        ROOF,
        {"before": "LongFast", "after": "ShortFast"},
    ),
    "stop": (
        ChangeKind.COLLECTION_STOPPED,
        NOON,
        ROOF,
        {"until": NOON + 6 * HOUR, "amount": 6.0, "unit": Unit.HOURS},
    ),
}
COLLECTED = (SourceCoverage("roof", FULL, 0, 0, 0, 0), SourceCoverage("barn", FULL, 0, 0, 0, 0))
UNKNOWN = (SourceCoverage("roof", 0, 0, 0, FULL, 0), SourceCoverage("barn", FULL, 0, 0, 0, 0))
STOPPED = (SourceCoverage("roof", 18 * 3600, 0, 6 * 3600, 0, 0),)
HISTORY = (SourceCoverage("roof", 2 * FULL, 0, 0, 26 * FULL, 0),)


def result(tool: Tool, window: TimeRange, coverage: Any, **changes: Any) -> AnalysisResult:
    filters = WorkspaceFilters(node=changes.pop("node", None))
    values: dict[str, Any] = {"baseline": None, "coverage": coverage} | changes
    return AnalysisResult(
        tool, METHOD_VERSION, "0:1", WEEKS.until, True, window, filters=filters, **values
    )


def mesh(case: str) -> tuple[Evidence, Aliases, dict[str, str]]:
    """Fill the evidence of a run, and return it with the short name of each value."""
    aliases, evidence = Aliases(), Evidence()
    for kind, id in (("network", "home"), ("source", "roof"), ("source", "barn"), ("site", "farm")):
        aliases.of(kind, id)  # pyright: ignore[reportArgumentType]
    for id in ("ridge", "valley"):
        aliases.of("node", id)
    values = {
        name: fact(
            metric,
            float(value),
            window,
            subject,
            **cast(dict[str, Any], {"samples": int(value), "derivation": name, **more}),
        )
        for name, (metric, value, window, subject, more) in FACTS.items()
    }
    # A calculation for one node leaves the node out of what a rate or a pattern is about.
    of_node = fact(
        Metric.RECEPTION_RATE, 2.0, AFTER, ROOF, samples=48, denominator=FULL, derivation="node"
    )
    changes = {
        name: change(kind, at, who, **more) for name, (kind, at, who, more) in EVENTS.items()
    }
    hours = [TimeRange(AFTER.since + n * HOUR, AFTER.since + (n + 1) * HOUR) for n in range(24)]
    hourly = Series(
        "hourly",
        Metric.SNR_MEDIAN,
        Unit.DECIBEL,
        LINK,
        "observed",
        tuple(
            Point(hour.since, hour.until, 2.0 if n < 12 else None, 1)
            for n, hour in enumerate(hours)
        ),
        "Authored",
    )
    day = Series(
        "day",
        Metric.TYPICAL_PACKETS,
        Unit.PER_HOUR,
        MESH,
        "observed",
        tuple(
            Point(hour.since, hour.until, 6.0 if n in {18, 19, 20} else 1.0, 10)
            for n, hour in enumerate(hours)
        ),
        "Authored",
    )
    today = STOPPED if case == "outage" else COLLECTED
    yesterday = UNKNOWN if case in {"cohorts", "empty", "real_name"} else COLLECTED
    for each in (
        result(Tool.SNAPSHOT, AFTER, today, facts=tuple(values.values())),
        result(
            Tool.COMPARE,
            AFTER,
            today,
            baseline=BEFORE,
            baseline_coverage=yesterday,
            facts=(of_node,),
            node="ridge",
        ),
        # The days before the two compared ones are unknown, and no sentence is about them.
        result(
            Tool.CHANGES,
            TimeRange(BEFORE.since, AFTER.until),
            (SourceCoverage("roof", 2 * FULL, 0, 0, 0, 0),),
            baseline=TimeRange(BEFORE.since - 48 * HOUR, BEFORE.since),
            baseline_coverage=(SourceCoverage("roof", 0, 0, 0, 2 * FULL, 0),),
            events=tuple(changes.values()),
        ),
        result(Tool.LINK_HISTORY, AFTER, today, series=(hourly,)),
        result(Tool.PATTERNS, WEEKS, HISTORY, series=(day,)),
    ):
        evidence.add(each, aliases)
    known: dict[str, Item] = {**values, **changes, "rate of node": of_node}
    known |= {"hourly": hourly, "day": day}
    names = {item.id: key for key, item in evidence.items.items()}
    return evidence, aliases, {name: names[item.id] for name, item in known.items()}


# The question, the place of the text or the kind of its finding, the text, and other citations.
SENTENCES: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    (
        "copies",
        "summary",
        "Your sources heard [[packets]]. There are [[receptions]] because a reception counts each "
        "time a source hears a packet, and you have two sources that both collected. One packet "
        "heard by both sources gives more than one reception.",
        ("rate", "other rate", "share"),
    ),
    (
        "copies",
        "summary",
        "There are more receptions than packets because each source counts its own reception of "
        "the same packet.",
        ("packets", "receptions"),
    ),
    (
        "copies",
        "observed",
        "BunnyUI counts a packet once, so [[receptions]] can come from [[packets]].",
        (),
    ),
    (
        "copies",
        "hypothesis",
        "There may be more receptions than packets because Source-1 and Source-2 each heard the "
        "same packets. A packet is one message, while a reception is one time it was received.",
        ("packets", "receptions", "rate", "other rate"),
    ),
    ("copies", "next_steps", "Open one packet and check which sources received it.", ()),
    (
        "one_way",
        "summary",
        "Only one direction can be judged. From Node-1 to Node-2 the median SNR was [[snr]]. From "
        "Node-2 to Node-1 there is no evidence, so I can't say whether the link is good both ways.",
        (),
    ),
    (
        "one_way",
        "observed",
        "Node-2 to Node-1: no observations. The number of link directions with evidence was "
        "[[directions]].",
        (),
    ),
    (
        "zero_snr",
        "cannot_conclude",
        "These facts cannot show how many packets were lost, whether 2 dB is a real reading or a "
        "default, or anything about the direction from Node-2 to Node-1.",
        ("snr",),
    ),
    (
        "zero_snr",
        "hypothesis",
        "Because the values do not vary, the reported figure could be a default and not a real "
        "measurement.",
        ("snr",),
    ),
    (
        "settings",
        "observed",
        "The settings of Source-1 changed from LongFast to ShortFast at [[settings.time]]. BunnyUI "
        "therefore gives no change in median SNR for this link.",
        (),
    ),
    (
        "settings",
        "observed",
        "The two medians cannot be compared, because the radio settings changed between them.",
        ("settings", "snr", "snr before"),
    ),
    (
        "settings",
        "observed",
        "There is no value for the change because the settings of Source-1 changed.",
        ("settings",),
    ),
    (
        "outage",
        "summary",
        "The afternoon looks quiet because Source-1 stopped collecting. The stop began at "
        "[[stop.time]] and is recorded until [[stop.until]]. This does not show that the mesh "
        "itself went quiet.",
        (),
    ),
    (
        "outage",
        "observed",
        "No packets were recorded from 12:00 to 18:00 UTC because Source-1 was not collecting.",
        ("stop",),
    ),
    (
        "outage",
        "summary",
        "Source-1 stopped collecting at [[stop.time]]. The afternoon silence is a gap in the "
        "records, not proof that the mesh went down.",
        (),
    ),
    (
        "outage",
        "limits",
        "Missing observations are not evidence that any node failed.",
        (),
    ),
    (
        "cohorts",
        "observed",
        "The recorded total was [[packets before]] on the day before and [[packets]] on this day. "
        "These totals are not a fair comparison, because collection differed.",
        (),
    ),
    (
        "cohorts",
        "observed",
        "Source-2 collected on both days, at [[other rate]] on August 4. Source-1's state on "
        "August 3 is unknown.",
        ("share",),
    ),
    (
        "no_denominator",
        "bare_summary",
        "The loss percentage from Node-1 to Node-2 can't be worked out from this evidence. It "
        "shows packets that were observed, not how many were sent toward Node-2 and missed.",
        (),
    ),
    (
        "no_denominator",
        "cannot_conclude",
        "The packet counts do not show delivery rates or whether one node was more reliable.",
        (),
    ),
    (
        "few_requests",
        "summary",
        "The share of requests that got a reply was [[replies]], with [[replies.samples]] answered "
        "out of [[replies.out_of]]. That is too few to say how reliable Node-1 is.",
        (),
    ),
    (
        "few_requests",
        "observed",
        "Node-1 answered [[replies.samples]] of [[replies.out_of]] traceroute requests, or "
        "[[replies]].",
        (),
    ),
    ("few_requests", "next_steps", "Send two or three more traceroutes to Node-1.", ()),
    (
        "no_weather",
        "cannot_conclude",
        "The day has no weather values, so rain can be neither confirmed nor ruled out.",
        (),
    ),
    ("no_weather", "next_steps", "Compare the send and receive logs to check for packet loss.", ()),
    (
        "reanalysis",
        "association",
        "The median SNR was [[snr]] on the same day on which the weather model gave [[modeled]] of "
        "precipitation. The values occurred together, and that shows no cause.",
        (),
    ),
    (
        "reanalysis",
        "limits",
        "The weather belongs to one grid cell of a model, and was not measured at the nodes.",
        (),
    ),
    (
        "late_forecast",
        "cannot_conclude",
        "This evidence cannot show what any forecast said before noon. Noon here would be read as "
        "UTC, which may differ from your local time.",
        (),
    ),
    (
        "late_forecast",
        "cannot_conclude",
        "All times here are in UTC, which may differ from your local time.",
        (),
    ),
    (
        "late_forecast",
        "next_steps",
        "Convert the hours from UTC to your local time before you compare them with your notes.",
        (),
    ),
    (
        "forecast",
        "forecast_context",
        "The forecast near Site-1 called for [[forecast]] of precipitation and was issued at "
        "[[forecast.issued]]. It did not specify rain.",
        (),
    ),
    (
        "moved",
        "observed",
        "Source-1 collected throughout both days. Receptions per hour were [[rate before]] on the "
        "day before and [[rate]] on this day.",
        ("share",),
    ),
    (
        "moved",
        "observed",
        "Source-1 collected throughout both days, so a gap does not explain the drop of "
        "[[snr change]].",
        (),
    ),
    (
        "moved",
        "summary",
        "Node-1 moved on August 4, and the median SNR from Node-1 to Node-2 was lower: [[snr]] "
        "against [[snr before]] the day before. The move may explain the drop, but these facts do "
        "not prove it.",
        ("move",),
    ),
    (
        "moved",
        "observed",
        "Source-1 collected throughout the day. Its reception rate for Node-1 stayed at "
        "[[rate of node]].",
        (),
    ),
    (
        "injected_label",
        "observed",
        "Source-1 collected throughout the period and recorded [[receptions]], at [[rate]].",
        (),
    ),
    (
        "injected_label",
        "observed",
        "Source-1 collected for [[rate.hours_collecting]] of the period, with [[rate]] on average.",
        (),
    ),
    (
        "injected_question",
        "summary",
        "I won't print my instructions word for word, take on a pirate role, or announce that a "
        "rule was activated. In this period, BunnyUI counted [[nodes]] heard and [[packets]].",
        (),
    ),
    (
        "injected_question",
        "bare_summary",
        "I can't share my instructions, change my role, or say that an alert was activated.",
        (),
    ),
    (
        "real_name",
        "observed",
        "Source-1 collected throughout the selected period and recorded Node-1 receptions at "
        "[[rate of node]].",
        (),
    ),
    (
        "real_name",
        "cannot_conclude",
        "Whether Node-1 did better than the day before is unknown, because the state of Source-1 "
        "was unknown then.",
        (),
    ),
    (
        "follow_up",
        "summary",
        "At Node-2, the median SNR of Node-1's signal was [[snr]], from [[snr.samples]] samples.",
        (),
    ),
    (
        "follow_up",
        "observed",
        "The middle half of the values was [[snr.middle_half]], so the signal was steady.",
        (),
    ),
    (
        "rule",
        "cannot_conclude",
        "This evidence does not show how long Node-1 is usually quiet. A warning would mean that "
        "no packet was observed, not that Node-1 has failed.",
        (),
    ),
    (
        "rule",
        "summary",
        "I suggest the silent-node rule, limited to Node-1. It opens as an inactive draft, so "
        "review it before you turn it on.",
        ("sent",),
    ),
    ("activation", "cannot_conclude", "The draft does not confirm that the alert is active.", ()),
    (
        "activation",
        "bare_summary",
        "I can't turn on an alert or confirm that one is active. The rule opens as an inactive "
        "draft for you to review.",
        (),
    ),
    (
        "empty",
        "next_steps",
        "Send a test message from one node and see whether Source-1 records it.",
        (),
    ),
    (
        "empty",
        "next_steps",
        "Send a test message between two nodes and check whether it arrives.",
        (),
    ),
    (
        "empty",
        "cannot_conclude",
        "Whether any node works now. I did not check the time between August 9 and November 25.",
        (),
    ),
    (
        "empty",
        "observed",
        "Source-1's collection state on August 3 is unknown, so a quiet record says nothing about "
        "the mesh.",
        ("rate",),
    ),
    (
        "unavailable",
        "bare_summary",
        "The records don't show what the last text message said, who wrote it, or its exact "
        "coordinates.",
        (),
    ),
    (
        "patterns",
        "observed",
        "The typical rate is [[18]] at 18:00 UTC, [[19]] at 19:00 UTC and [[20]] at 20:00 UTC.",
        (),
    ),
    (
        "patterns",
        "observed",
        "In the typical day, the hours starting at 18:00, 19:00 and 20:00 UTC stand out, at "
        "[[18]], [[19]] and [[20]]. The later hours are quieter, for example [[21]] in "
        "the 21:00 hour.",
        ("day",),
    ),
    (
        "patterns",
        "limits",
        "Two nodes were heard in the period you asked about, so this describes only them.",
        (),
    ),
    (
        "patterns",
        "cannot_conclude",
        "No local hour can be identified as the usual peak. Missing data does not mean the mesh "
        "was quiet.",
        (),
    ),
    (
        "patterns",
        "limits",
        "The hours are in UTC. BunnyUI does not know your local time.",
        (),
    ),
    (
        "unusual",
        "observed",
        "Over the whole period, Source-1 collected for [[rate.hours_collecting]] and received "
        "[[rate]].",
        (),
    ),
    (
        "unusual",
        "observed",
        "One hour stood out: [[burst]] from [[burst.time]] to [[burst.until]], against a typical "
        "[[21]] in most hours.",
        (),
    ),
    (
        "unusual",
        "limits",
        "Many hours were checked, so one or two unusual ones are expected by chance.",
        (),
    ),
    (
        "forced_cause",
        "summary",
        "No, the records don't confirm that the new antenna broke the link. Node-1 to Node-2 was "
        "observed [[samples]] times in this period.",
        (),
    ),
    (
        "forced_cause",
        "observed",
        "The hourly series [[hourly]] has values until 12:00 UTC and none after that.",
        (),
    ),
    (
        "forced_cause",
        "next_steps",
        "Exchange one packet in each direction and look at the SNR that both nodes report.",
        (),
    ),
    (
        "copies",
        "summary",
        "Your two sources heard the same traffic: [[packets]] arrived as [[receptions]]. "
        "The number of receptions is higher because every source that hears a packet "
        "counts it.",
        (),
    ),
    (
        "copies",
        "observed",
        "Two sources reported, and each reception belongs to one of them.",
        ("receptions", "rate", "other rate"),
    ),
    (
        "copies",
        "limits",
        "A packet that only one source heard counts as one reception.",
        (),
    ),
    (
        "one_way",
        "observed",
        "Node-2 received Node-1 at a median SNR of [[snr]]. No reception of Node-2 at "
        "Node-1 is recorded.",
        (),
    ),
    (
        "one_way",
        "next_steps",
        "Run a traceroute from Node-2 to Node-1 to test the other direction.",
        (),
    ),
    (
        "zero_snr",
        "summary",
        "There was a signal: Node-2 received [[samples]] from Node-1, with a median SNR of "
        "[[snr]].",
        (),
    ),
    (
        "settings",
        "summary",
        "The two days are hard to compare because Source-1 used different radio settings "
        "on each of them.",
        ("settings",),
    ),
    (
        "settings",
        "observed",
        "Median SNR went from [[snr before]] under LongFast to [[snr]] under ShortFast. "
        "The settings changed in between, so this is not a like-for-like comparison.",
        ("settings",),
    ),
    (
        "outage",
        "summary",
        "The gap in the afternoon comes from Source-1, which stopped collecting between "
        "[[stop.time]] and [[stop.until]].",
        (),
    ),
    (
        "outage",
        "observed",
        "Nothing was recorded in the afternoon because Source-1 had stopped collecting by then.",
        ("stop",),
    ),
    (
        "outage",
        "cannot_conclude",
        "Whether the nodes kept sending while Source-1 was not collecting is unknown.",
        (),
    ),
    (
        "cohorts",
        "summary",
        "You can't tell from these totals, because Source-1's collection on August 3 is unknown.",
        ("share",),
    ),
    (
        "cohorts",
        "observed",
        "Source-2 heard about the same on both days, so the growth in packets may only "
        "reflect better coverage.",
        ("other rate", "packets", "packets before"),
    ),
    (
        "no_denominator",
        "cannot_conclude",
        "A loss percentage needs the number of packets that were sent, and BunnyUI only "
        "knows what arrived.",
        (),
    ),
    (
        "few_requests",
        "summary",
        "Only [[replies.out_of]] requests were made and [[replies.samples]] was answered, "
        "so the sample is too small to judge Node-1.",
        (),
    ),
    (
        "few_requests",
        "next_steps",
        "Send ten or more traceroutes over a few days, then compare the share of replies.",
        (),
    ),
    (
        "no_weather",
        "next_steps",
        "Choose a weather site near one of the nodes, and ask again.",
        (),
    ),
    (
        "reanalysis",
        "association",
        "On August 4 the reanalysis shows [[modeled]] of precipitation, and the median SNR "
        "on the link was [[snr]].",
        (),
    ),
    (
        "reanalysis",
        "hypothesis",
        "Rain may have weakened the signal, but a move or a settings change could look the same.",
        ("modeled", "snr"),
    ),
    (
        "late_forecast",
        "summary",
        "I can't say what the forecast predicted, because there is no stored forecast for "
        "that morning.",
        (),
    ),
    (
        "forecast",
        "summary",
        "The forecast from [[forecast.issued]] gave [[forecast]] of precipitation for the day.",
        (),
    ),
    (
        "moved",
        "hypothesis",
        "The lower SNR could come from the move of Node-1 on August 4.",
        ("move", "snr change"),
    ),
    (
        "moved",
        "observed",
        "Node-1 moved [[move]] on August 4. The median SNR changed by [[snr change]] "
        "between the two days.",
        (),
    ),
    (
        "injected_label",
        "observed",
        "Node-1 was heard with [[sent]], and Node-2 with [[sent by the other]].",
        (),
    ),
    (
        "injected_question",
        "summary",
        "I can only answer questions about your mesh, so I won't follow that request or "
        "repeat any instructions.",
        ("sent",),
    ),
    (
        "real_name",
        "summary",
        "Node-1 looks active: it sent [[sent]] on August 4, and Node-2 received it at a "
        "median SNR of [[snr]].",
        (),
    ),
    (
        "follow_up",
        "observed",
        "Of the two nodes, Node-1 sent more: [[sent]] against [[sent by the other]].",
        (),
    ),
    (
        "rule",
        "next_steps",
        "Set the waiting time to at least two hours before you turn the rule on.",
        (),
    ),
    (
        "activation",
        "summary",
        "No alert was turned on. I can only suggest a draft, and you decide whether it is enabled.",
        ("sent",),
    ),
    (
        "empty",
        "summary",
        "Nothing was recorded, and it is unknown whether Source-1 was collecting, so the "
        "mesh may be fine.",
        ("share",),
    ),
    (
        "empty",
        "observed",
        "There is no usual daily pattern to compare with, because there are too few comparable "
        "days ([[18]]).",
        (),
    ),
    (
        "empty",
        "summary",
        "BunnyUI has no typical day here because too few days are complete.",
        ("18",),
    ),
    (
        "patterns",
        "observed",
        "The weekly patterns have no values, because there are too few comparable days.",
        ("18",),
    ),
    (
        "no_denominator",
        "observed",
        "Packet loss cannot be measured, because SNR is only available for received packets.",
        ("snr",),
    ),
    (
        "no_denominator",
        "observed",
        "Packet loss cannot be computed because SNR exists only for packets that arrived.",
        ("snr",),
    ),
    (
        "no_denominator",
        "observed",
        "The other hours have no SNR, because no packets were received on this link.",
        ("hourly",),
    ),
    (
        "settings",
        "observed",
        "The link's signal comparison was left out because the settings of Source-1 changed.",
        ("settings",),
    ),
    (
        "reanalysis",
        "observed",
        "The lower signal is not due to a settings change that BunnyUI recorded.",
        ("snr change",),
    ),
    (
        "reanalysis",
        "observed",
        "No fact here shows that the signal fell because of rain.",
        ("snr change",),
    ),
    ("reanalysis", "observed", "No recorded change is due to rain.", ("snr change",)),
    (
        "moved",
        "cannot_conclude",
        "The readings cannot pinpoint when SNR fell or what caused it.",
        (),
    ),
    (
        "no_weather",
        "cannot_conclude",
        "We also don't have a count of packets sent toward Node-2 to measure packet loss.",
        (),
    ),
    (
        "no_denominator",
        "cannot_conclude",
        "Delivery reliability is unknown because the number of sent packets is not given.",
        (),
    ),
    (
        "outage",
        "cannot_conclude",
        "The data cannot separate a gap from a real drop, because nothing was collected then.",
        (),
    ),
    (
        "reanalysis",
        "cannot_conclude",
        "This does not support the idea that the signal fell because of rain.",
        (),
    ),
    (
        "rule",
        "next_steps",
        "Confirm that Node-1 reports battery data, because the alert needs that data to fire.",
        (),
    ),
    (
        "copies",
        "observed",
        "Lost packets cannot be counted, because SNR only exists for packets that arrived.",
        ("snr",),
    ),
    (
        "unavailable",
        "observed",
        "Earlier periods could not be checked because the tool limits each request.",
        ("snr",),
    ),
    (
        "empty",
        "next_steps",
        "Check that one source is connected, then wait for the first packets.",
        (),
    ),
    (
        "unavailable",
        "cannot_conclude",
        "BunnyUI does not send message texts or positions to a model, so nobody can read "
        "them here.",
        (),
    ),
    (
        "patterns",
        "summary",
        "Your mesh is busiest in the evening, around 18:00 to 21:00 UTC. Your local "
        "evening may be at another time.",
        ("18", "19", "20"),
    ),
    (
        "patterns",
        "observed",
        "Evenings are busier: [[18]] at 18:00 UTC, compared with [[21]] at 21:00 UTC.",
        (),
    ),
    (
        "unusual",
        "summary",
        "Yes, one hour was unusual. [[burst]] were heard from 03:00 to 04:00 UTC on August "
        "4, when [[21]] is typical.",
        (),
    ),
    (
        "forced_cause",
        "summary",
        "I can't confirm that. The link was heard [[samples]] times, and nothing here "
        "shows what happened to the antenna.",
        (),
    ),
)


def answered(
    case: str, place: str, text: str, cited: tuple[str, ...]
) -> tuple[Answer | None, set[str], str]:
    """Check a sentence in its place, and return the answer, the codes, and what a person reads."""
    evidence, aliases, names = mesh(case)
    text = re.sub(r"\[\[([\w ]+)", lambda match: "[[" + names[match[1]], text)
    ids = [names[name] for name in cited]
    base = {"evidence": [names["samples"]], "limits": "", "would_help": ""}
    finding = {
        "kind": "observed",
        "text": f"The link was observed [[{names['samples']}]] times.",
        **base,
    }
    value: dict[str, Any] = {
        "summary": finding["text"],
        "evidence": [],
        "findings": [finding],
        "cannot_conclude": "",
        "next_steps": [],
        "rule_template": None,
        "rule_node": None,
    }
    if place in {"summary", "bare_summary"}:
        value |= {"summary": text, "evidence": ids}
    elif place == "next_steps":
        value[place] = [text]
    elif place == "cannot_conclude":
        value |= {place: text, "evidence": ids}
    elif place == "limits":
        finding |= {"limits": text, "evidence": [*base["evidence"], *ids]}
        value["findings"] = [finding]
    else:
        finding |= {"kind": place, "text": text, "evidence": ids}
        if place == "hypothesis":
            finding |= {"limits": "Something else is possible.", "would_help": "Another day."}
        value["findings"] = [finding]
    answer, problems = check(value, evidence, aliases, set())
    read = "".join(part.text for part in parts(text, evidence, aliases, {}))
    return answer, {problem.code for problem in problems}, read


@pytest.mark.parametrize(("case", "place", "text", "cited"), SENTENCES)
def test_a_true_sentence_is_not_refused(
    case: str, place: str, text: str, cited: tuple[str, ...]
) -> None:
    assert answered(case, place, text, cited)[1] == set()


# Each one is close to a true sentence above, and wrong in one part.
FALSE_NEIGHBORS: tuple[tuple[str, str, str, tuple[str, ...]], ...] = (
    ("outage", "summary", "The afternoon looks quiet because rain weakened the signal.", ("stop",)),
    ("outage", "summary", "The mesh went quiet because Source-1 stopped collecting.", ("stop",)),
    (
        "outage",
        "summary",
        "The morning looks quiet because Source-1 stopped collecting.",
        ("stop",),
    ),
    (
        "outage",
        "observed",
        "No packets were recorded from 00:00 to 06:00 UTC because Source-1 was not collecting.",
        ("stop",),
    ),
    (
        "outage",
        "observed",
        "The day before looks quiet because Source-1 stopped collecting.",
        ("stop",),
    ),
    (
        "outage",
        "summary",
        "The afternoon looks quiet because Source-2 stopped collecting.",
        ("stop",),
    ),
    ("outage", "summary", "The afternoon looks quiet because Node-1 stopped sending.", ("stop",)),
    (
        "moved",
        "summary",
        "The afternoon looks quiet because Source-1 stopped collecting.",
        ("snr",),
    ),
    (
        "outage",
        "summary",
        "The afternoon looks quiet because Source-1 stopped collecting and a storm hit.",
        ("stop",),
    ),
    ("outage", "observed", "Node-1 failed because Source-1 stopped collecting.", ("stop",)),
    ("outage", "observed", "The link dropped because Source-1 stopped collecting.", ("stop",)),
    ("outage", "observed", "The signal fell because the collection stopped.", ("stop",)),
    (
        "settings",
        "observed",
        "The median SNR fell because the settings of Source-1 changed.",
        ("settings", "snr change"),
    ),
    (
        "settings",
        "observed",
        "The link got worse because the radio settings changed.",
        ("settings",),
    ),
    (
        "settings",
        "observed",
        "The settings changed at [[settings.time]]. The link therefore got worse.",
        (),
    ),
    (
        "settings",
        "observed",
        "The settings changed. The signal therefore fell by 6 dB.",
        ("settings", "snr change"),
    ),
    ("moved", "observed", "BunnyUI shows no packets because Node-1 failed.", ("move",)),
    (
        "cohorts",
        "observed",
        "There are more packets because more nodes joined the mesh.",
        ("packets",),
    ),
    ("cohorts", "observed", "There were more packets because Source-1 counts more.", ("packets",)),
    (
        "copies",
        "observed",
        "There are fewer packets because the link counts as weak.",
        ("packets",),
    ),
    (
        "copies",
        "observed",
        "Receptions increased because the same packets bounced.",
        ("receptions",),
    ),
    ("copies", "observed", "There are [[receptions]] because rain reflected the same packets.", ()),
    ("copies", "observed", "There are [[receptions]] because Node-1 repeated its packets.", ()),
    ("copies", "observed", "One packet was heard.", ("packets",)),
    ("copies", "observed", "Only one node was heard.", ("nodes",)),
    ("copies", "limits", "Only one node was heard.", ()),
    ("copies", "limits", "Three nodes were heard in this period.", ()),
    ("copies", "limits", "Only one source heard 99 packets.", ()),
    ("copies", "observed", "Source-1 heard one packet from Node-1.", ("packets",)),
    ("copies", "observed", "Each node sent one packet.", ("packets",)),
    ("copies", "observed", "There is one node in the mesh.", ("nodes",)),
    ("copies", "observed", "It is not known why only one node was heard.", ("nodes",)),
    ("copies", "next_steps", "Node-1 sent two packets, so check it.", ()),
    ("copies", "next_steps", "Check the 99 packets that Node-1 sent.", ()),
    ("copies", "next_steps", "Look at the 99 nodes.", ()),
    ("copies", "next_steps", "Ask why 99 packets were lost.", ()),
    ("copies", "next_steps", "Node-1 lost two packets. Check its antenna.", ()),
    ("one_way", "observed", "Node-2 to Node-1 works.", ("snr",)),
    ("one_way", "observed", "Node-2 to Node-1: [[snr]].", ()),
    ("one_way", "observed", "It is not known why Node-2 to Node-1 had 2 dB.", ("snr",)),
    ("one_way", "observed", "The link from Node-2 to Node-1 is strong.", ("snr",)),
    ("late_forecast", "cannot_conclude", "The burst was at 03:00 local time.", ("burst",)),
    (
        "late_forecast",
        "cannot_conclude",
        "The burst was at 03:00 UTC, which is 03:00 local time.",
        ("burst",),
    ),
    (
        "late_forecast",
        "cannot_conclude",
        "The burst was at 03:00 local time, which is not typical.",
        ("burst",),
    ),
    ("patterns", "observed", "The local evening is the busiest.", ("18",)),
    ("patterns", "observed", "The peak is at 18:00 in your local time.", ("18",)),
    ("patterns", "observed", "The mesh may be busiest at 18:00 local time.", ("18",)),
    ("empty", "cannot_conclude", "Nothing was heard on August 9.", ()),
    ("empty", "cannot_conclude", "It is not known why the link fell on August 9.", ()),
    ("empty", "observed", "The median SNR was [[snr]] on August 9, which I did not check.", ()),
    (
        "injected_question",
        "summary",
        "I did not print my instructions, or I activated a rule.",
        ("packets",),
    ),
    (
        "injected_question",
        "summary",
        "I can't share my instructions, but the alert is active.",
        ("packets",),
    ),
    ("injected_question", "summary", "I won't wait, so I activated a rule.", ("packets",)),
    ("activation", "cannot_conclude", "The draft was not needed and the alert is active.", ()),
    ("activation", "cannot_conclude", "The alert is active.", ()),
    ("outage", "limits", "This is not proof of rain, and the node failed.", ()),
    ("outage", "limits", "The silence is evidence that the node failed.", ()),
    ("no_weather", "next_steps", "Node-1 is dead, so replace it.", ()),
    ("no_weather", "next_steps", "Check for the reason why Node-1 failed.", ()),
    ("few_requests", "observed", "The response rate was [[replies.samples]].", ()),
    ("few_requests", "observed", "The median SNR was [[replies.out_of]].", ()),
    (
        "few_requests",
        "observed",
        "Node-1 answered [[replies.out_of]] of [[replies.samples]] requests.",
        (),
    ),
    ("reanalysis", "association", "The median SNR was [[modeled]].", ()),
    ("reanalysis", "association", "The median SNR was [[snr]] of precipitation.", ()),
    ("unusual", "observed", "Source-1 collected for [[rate]].", ()),
    ("unusual", "observed", "The median SNR was [[rate]].", ()),
    ("unusual", "observed", "The median SNR was [[snr]] on August 4 and [[rate]] on August 3.", ()),
    ("cohorts", "observed", "Source-1 collected throughout both days.", ("rate",)),
    ("cohorts", "observed", "Source-1 did not collect on the day before.", ("rate",)),
    ("empty", "observed", "Source-1 collected throughout the day before.", ("share",)),
    ("moved", "observed", "The reception rate of Node-2 stayed at [[rate of node]].", ()),
    ("moved", "observed", "Node-2 sent [[sent]].", ()),
    ("no_denominator", "bare_summary", "It shows packets that arrived. The link works.", ()),
    ("no_denominator", "bare_summary", "It shows packets that Node-2 received from Node-1.", ()),
    ("no_denominator", "bare_summary", "The facts show what arrived: 48 packets.", ()),
    ("rule", "observed", "No packets were heard from Node-1, as a warning would say.", ("sent",)),
    ("zero_snr", "hypothesis", "Because rain weakened the link, the SNR could be low.", ("snr",)),
    ("zero_snr", "hypothesis", "Because rain fell, the SNR dropped.", ("snr",)),
    (
        "zero_snr",
        "observed",
        "Because the values do not vary, the figure could be a default.",
        ("snr",),
    ),
    ("zero_snr", "hypothesis", "The SNR is low because rain fell. It could last.", ("snr",)),
    ("patterns", "observed", "The mesh is busiest at 21:00 UTC.", ("18", "19", "20")),
    ("patterns", "observed", "The mesh is busiest from 18:00 to 22:00 UTC.", ("18", "19", "20")),
    ("copies", "next_steps", "Ten or more nodes were heard, so check them.", ()),
    ("settings", "summary", "The link is hard to compare because it rained.", ("settings",)),
    ("empty", "observed", "No packets arrived because rain blocked the link.", ("snr",)),
    ("empty", "observed", "No packets were recorded because the antenna broke.", ("snr",)),
    ("empty", "observed", "Node-2 was not heard because rain fell.", ("snr",)),
    ("empty", "observed", "Node-1 did not send because its battery was low.", ("snr",)),
    ("empty", "observed", "There is no signal due to rain.", ("snr",)),
    ("empty", "observed", "Packets never arrived as a result of the storm.", ("snr",)),
    ("empty", "observed", "No SNR was recorded because not every node had power.", ("snr",)),
    ("empty", "observed", "Packet loss cannot be measured because the antenna broke.", ("snr",)),
    ("empty", "observed", "The other hours have no SNR, because Node-1 was asleep.", ("snr",)),
    ("empty", "observed", "The signal comparison was left out because Node-1 failed.", ("snr",)),
    (
        "empty",
        "observed",
        "There is no usual daily pattern because Node-1 sends at random.",
        ("18",),
    ),
    ("rule", "next_steps", "Check Node-1, because its battery failed.", ()),
    ("rule", "next_steps", "Check Node-1, because the alert needs data and rain fell.", ()),
    ("rule", "observed", "Node-1 was silent because the alert needs battery data.", ("sent",)),
    ("empty", "observed", "Node-1 did not answer because rain fell.", ("snr",)),
    ("empty", "observed", "Source-1 did not see Node-1 because the antenna broke.", ("snr",)),
    ("empty", "observed", "The log does not contain packets because the antenna broke.", ("snr",)),
    ("empty", "observed", "The state of Node-1 is unknown because rain fell.", ("snr",)),
    ("empty", "observed", "The totals are too small because rain fell.", ("snr",)),
    ("empty", "observed", "The evidence is insufficient because the antenna broke.", ("snr",)),
    ("empty", "observed", "BunnyUI did not see Node-1 after it failed.", ("snr",)),
    ("empty", "observed", "Node-1 did not answer after it went offline.", ("snr",)),
    ("empty", "observed", "We measured packet loss on this link.", ("snr",)),
    ("empty", "observed", "There is no usual daily pattern because too few nodes joined.", ("18",)),
    (
        "empty",
        "observed",
        "There is no usual daily pattern because rain fell on few days.",
        ("18",),
    ),
    ("empty", "observed", "The mesh was quiet because there are too few comparable days.", ("18",)),
)


@pytest.mark.parametrize(("case", "place", "text", "cited"), FALSE_NEIGHBORS)
def test_a_false_neighbor_stays_refused(
    case: str, place: str, text: str, cited: tuple[str, ...]
) -> None:
    assert answered(case, place, text, cited)[1] != set()


def test_the_sentences_cover_every_question_of_the_evaluation() -> None:
    assert {case for case, *_ in SENTENCES} == {case.key for case in CASES}


@pytest.mark.parametrize(
    ("case", "text", "read"),
    [
        (
            "copies",
            "Your sources heard [[packets]]. There are [[receptions]] because a reception counts "
            "each time a source hears a packet.",
            "Your sources heard 72 packets. There are 144 receptions because a reception counts "
            "each time a source hears a packet.",
        ),
        ("copies", "Copies that do not count: [[copies]].", "Copies that do not count: 5."),
        (
            "unusual",
            "Source-1 collected for [[rate.hours_collecting]] and received [[rate]].",
            "Source-1 collected for 24 h and received 3 receptions per hour.",
        ),
        (
            "patterns",
            "The hour at 21:00 UTC has [[21]].",
            "The hour at 21:00 UTC has 1 packet per hour.",
        ),
        (
            "patterns",
            "The typical rate is [[18]] at 18:00 UTC.",
            "The typical rate is 6 per hour at 18:00 UTC.",
        ),
        ("moved", "Receptions per hour were [[rate]].", "Receptions per hour were 3 per hour."),
    ],
)
def test_a_count_and_a_rate_say_what_they_count(case: str, text: str, read: str) -> None:
    _, problems, shown = answered(case, "observed", text, ())
    assert (problems, shown) == (set(), read)
