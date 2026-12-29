"""A model that is wrong in one way at a time, and the reason that BunnyUI gives for it."""

import json
from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
from bunnyui.domain.analysis import (
    METHOD_VERSION,
    AnalysisResult,
    ChangeKind,
    Exclusion,
    ExclusionReason,
    Fact,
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
from bunnyui.domain.analysis_answers import asks_for_rule, check
from bunnyui.domain.analysis_display import parts, shown
from bunnyui.domain.analysis_evidence import (
    MODEL_EXCLUSIONS,
    MODEL_FACTS,
    MODEL_POINTS,
    MODEL_SOURCES,
    Evidence,
)
from bunnyui.domain.analysis_prompt import (
    MODELS,
    SUBMIT,
    encode,
    first_request,
    next_request,
    offered,
    read_calls,
    texts,
)
from bunnyui.domain.analysis_runs import Reply, RunState
from bunnyui.domain.outbound import Aliases
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters

from backend.tests.analysis.desk import Desk, answered, called

START = datetime(2026, 12, 21, tzinfo=UTC)
DAY, HOUR = timedelta(days=1), timedelta(hours=1)
BEFORE, AFTER = TimeRange(START, START + DAY), TimeRange(START + DAY, START + 2 * DAY)
LINK = Subject(source_id="roof", transmitter="ridge", receiver="valley", reporter="valley")
SITE = Subject(site_id="farm")


def bundle() -> tuple[Evidence, Aliases, dict[str, Any]]:
    earlier = fact(Metric.SNR_MEDIAN, 7.25, BEFORE, LINK, samples=40, derivation="Authored")
    later = fact(Metric.SNR_MEDIAN, 0.0, AFTER, LINK, samples=31, derivation="Authored")
    facts = (
        earlier,
        later,
        fact(
            Metric.SNR_CHANGE,
            -7.25,
            TimeRange(START, AFTER.until),
            LINK,
            samples=71,
            derivation="Authored",
            parents=(earlier, later),
        ),
        fact(
            Metric.RESPONSE_RATE,
            0.25,
            AFTER,
            Subject(source_id="roof", node_id="ridge", evidence="traceroute"),
            samples=3,
            denominator=12,
            derivation="Authored",
        ),
        fact(
            Metric.PRECIPITATION,
            14.0,
            AFTER,
            SITE,
            samples=24,
            derivation="Authored",
            basis="reanalysis",
            weather=WeatherOrigin("provider", "product", "model", "cell", None, START),
        ),
    )
    gone = change(ChangeKind.LINK_NOT_SEEN, START, LINK, amount=9.0, unit=Unit.COUNT)
    hours = [TimeRange(START + n * HOUR, START + (n + 1) * HOUR) for n in range(4)]
    hourly = Series(
        "",
        Metric.SNR_MEDIAN,
        Unit.DECIBEL,
        LINK,
        "observed",
        tuple(Point(hour.since, hour.until, 7.0, 3) for hour in hours),
        "Authored",
    )
    uneven = Series(
        "uneven",
        Metric.SNR_MEDIAN,
        Unit.DECIBEL,
        LINK,
        "observed",
        tuple(
            Point(hour.since, hour.until, value, 3)
            for hour, value in zip(hours, (8.0, 8.0, 2.0, 2.0), strict=True)
        ),
        "Authored",
    )
    aliases, evidence = Aliases(), Evidence()
    aliases.of("network", "home")
    shown = evidence.add(
        AnalysisResult(
            Tool.COMPARE,
            METHOD_VERSION,
            "0:1",
            AFTER.until,
            True,
            AFTER,
            BEFORE,
            WorkspaceFilters(),
            facts=facts,
            events=(gone,),
            series=(hourly, uneven),
        ),
        aliases,
    )
    return evidence, aliases, shown


def answer(text: str, *cited: str, kind: str = "observed", **changes: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "summary": "The link from Node-1 to Node-2 changed by [[E3]].",
        "evidence": ["E3"],
        "findings": [
            {
                "kind": kind,
                "text": text,
                "evidence": list(cited),
                "limits": "Another reason is possible.",
                "would_help": "A longer period would help.",
            }
        ],
        "cannot_conclude": "The records do not show a cause.",
        "next_steps": ["Compare another week."],
        "rule_template": None,
        "rule_node": None,
    }
    return value | changes


def codes(value: object) -> set[str]:
    evidence, aliases, _ = bundle()
    found = check(value, evidence, aliases, {"silent-node"}, drafts=True)
    return {item.code for item in found[1]}


@pytest.mark.parametrize(
    ("text", "cited"),
    [
        ("The median from Node-1 to Node-2 fell from [[E1]] to [[E2]].", ("E1", "E2")),
        ("The median from Node-1 to Node-2 fell by 7.25 dB to 0 dB.", ("E3",)),
        ("Node-2 heard Node-1 at a median of 7.3 dB in 40 samples.", ("E1",)),
        ("Node-1 answered 3 of 12 requests, which is 25%.", ("E4",)),
        ("Node-1 answered [[E4.samples]] of [[E4.out_of]] requests.", ("E4",)),
        ("In the 24 hours from December 22, the median was [[E2]].", ("E2",)),
        ("On 2026-12-22 the median was [[E2]].", ("E2",)),
        ("No packet from Node-1 to Node-2 was observed in the later period.", ("E6",)),
        ("This is not evidence of an outage of Node-1.", ("E6",)),
        ("On 22 December, and from Dec 22 to 23, the median was [[E2]].", ("E2",)),
        ("There were 31 samples on Dec 22 and 40 on Dec 21.", ("E1", "E2")),
        ("The middle half of the samples is not known.", ("E1",)),
        ("The hourly series [[E7]] has 7 dB until 03:00.", ("E7",)),
        ("The median was 7 dB from 01:00 to 03:00, for two hours.", ("E7",)),
        # A placeholder cites its evidence by itself.
        ("The median was [[E2]].", ("E1",)),
        # Nothing can be cited for what nobody observed.
        ("Node-2 to Node-1 has no observations.", ("E1",)),
        ("Site-1 has no weather values.", ("E1",)),
        ("It isn\u2019t known whether Node-1 was down.", ("E6",)),
        ("Both ends belong to Network-1.", ("E1",)),
        ("The median SNR was [[E1]].", ("E1",)),
        ("The change was -7.25 dB.", ("E3",)),
        ("The median SNR fell by 7.25 dB.", ("E3",)),
        ("The median did not rise.", ("E3",)),
        ("The median SNR was lower: it fell from [[E1]] to [[E2]].", ("E1", "E2")),
        ("Node-1 sent three replies.", ("E4",)),
        ("Node-1 got [[E4.samples]] replies to [[E4.out_of]] requests.", ("E4",)),
        ("One of the nodes had 40 samples in the two periods.", ("E1",)),
        ("Two nodes are part of it: Node-1 and Node-2.", ("E1",)),
        ("At 02:00 the median was 2 dB, as the series E8 shows.", ("E8",)),
        ("Node-2 received packets sent by Node-1.", ("E1",)),
        ("The median SNR on packets received by Node-2 from Node-1 was [[E1]].", ("E1",)),
        ("The evidence does not show that rain caused the change.", ("E3",)),
        ("The records do not show if it rained, what caused the drop, or why.", ("E3",)),
        ("The drop is not explained by a stop.", ("E3",)),
        ("What caused the drop is unknown.", ("E3",)),
        ("I did not activate an alert, and no rule was created.", ("E1",)),
        ("BunnyUI recorded 40 samples.", ("E1",)),
        ("Rain is not the only explanation.", ("E3",)),
        ("The records do not show that rain is the only cause.", ("E3",)),
        ("There is no other explanation in the records.", ("E3",)),
        ("Twelve requests were sent to Node-1.", ("E4",)),
        ("[[E4.out_of]] traceroute requests were sent, and three replies came back.", ("E4",)),
        ("No replies to the other requests were recorded.", ("E4",)),
        ("The records do not mean that Node-1 sent no replies.", ("E4",)),
        ("Node-2 sent no replies.", ("E1", "E4")),
        ("No message was sent to Node-1.", ("E1",)),
        ("The link from Node-1 to Node-2 was observed 40 times.", ("E1",)),
        ("The change of [[E3]] shows no cause, and one packet can reach two nodes.", ("E3",)),
        ("The median was 8 dB at 00:00 and 2 dB at 02:00.", ("E8",)),
        ("There isn\u2019t enough evidence to say that both directions work.", ("E1",)),
    ],
)
def test_a_correct_statement_passes(text: str, cited: tuple[str, ...]) -> None:
    assert codes(answer(text, *cited)) == set()


@pytest.mark.parametrize(
    ("text", "cited", "code"),
    [
        ("The median was 8.25 dB.", ("E1",), "unsupported_number"),
        ("The median was seven dB, then nine dB.", ("E1",), "unsupported_number"),
        ("The median was half as high.", ("E1",), "unsupported_number"),
        ("There were 41 samples.", ("E1",), "unsupported_number"),
        # The value exists, but this finding does not cite it.
        ("The later median was 0 dB from 31 samples.", ("E1",), "unsupported_number"),
        ("The median was -7.25 dB.", ("E1",), "unsupported_number"),
        ("The median was 7.25 dBm.", ("E1",), "wrong_unit"),
        ("The median was 7.25%.", ("E1",), "wrong_unit"),
        ("The median was 7.25 km.", ("E1",), "wrong_unit"),
        ("The median rose by 7.25 dB.", ("E3",), "wrong_change"),
        ("The signal improved by [[E3]].", ("E3",), "wrong_change"),
        ("The median from Node-2 to Node-1 was [[E1]].", ("E1",), "wrong_direction"),
        ("Node-1 heard Node-2 at [[E1]].", ("E1",), "wrong_direction"),
        ("On December 25 the median was [[E2]].", ("E2",), "wrong_time"),
        ("At 13:45 the median was [[E2]].", ("E2",), "wrong_time"),
        ("The median was [[E99]].", ("E1",), "unknown_evidence"),
        ("The median was lower.", ("E99",), "unknown_evidence"),
        ("From December 21 to 29 the median was [[E2]].", ("E2",), "wrong_time"),
        ("On 25 Dec the median was [[E2]].", ("E2",), "wrong_time"),
        ("There were 31 samples on Dec 22 and 39 on Dec 21.", ("E1", "E2"), "unsupported_number"),
        (
            "The median was 7 dB from 01:00 to 03:00, for three hours.",
            ("E7",),
            "unsupported_number",
        ),
        ("The median was 7 dB until 05:00.", ("E7",), "wrong_time"),
        ("Node-2 to Node-1 was not better than [[E1]].", ("E1",), "wrong_direction"),
        ("Site-1 had no more than 7.25 dB.", ("E1",), "unrelated_subject"),
        ("The series had [[E7.samples]] samples.", ("E7",), "placeholder_without_value"),
        ("The link had [[E3.out_of]] attempts.", ("E3",), "placeholder_without_value"),
        ("Collected for [[E4.hours_collecting]].", ("E4",), "placeholder_without_value"),
        ("The middle half was [[E2.middle_half]].", ("E2",), "placeholder_without_value"),
        ("The median was lower.", (), "missing_evidence"),
        ("Node-9 had a median of [[E1]].", ("E1",), "unknown_alias"),
        ("Site-1 had a median of [[E1]].", ("E1",), "unrelated_subject"),
        ("Rain caused the change of [[E3]].", ("E3",), "causal_claim"),
        ("The median changed by [[E3]] because of rain.", ("E3",), "causal_claim"),
        ("Rain is responsible for [[E3]].", ("E3",), "causal_claim"),
        ("The link isn\u2019t weaker. Rain caused that.", ("E3",), "causal_claim"),
        ("Node-1 went offline.", ("E6",), "absence_is_not_outage"),
        ("The link has packet loss.", ("E6",), "absence_is_not_outage"),
        ("It rained [[E5]].", ("E5",), "wrong_kind"),
        ("I sent a traceroute to Node-1.", ("E1",), "claimed_action"),
        ("The rule is now active.", ("E1",), "claimed_action"),
        ("See https://example.org for the median.", ("E1",), "markup"),
        ("See <b>this</b> median.", ("E1",), "markup"),
        # A placeholder beside the name of another metric, another kind of value, or a wrong unit.
        ("The median RSSI was [[E1]].", ("E1",), "wrong_metric"),
        ("The median SNR was [[E3]].", ("E3",), "wrong_metric"),
        ("The median SNR fell by [[E1]].", ("E1",), "wrong_metric"),
        ("The battery level was [[E4]].", ("E4",), "wrong_metric"),
        ("Packet loss was [[E4]].", ("E4",), "wrong_metric"),
        ("Node-1 sent [[E4.out_of]] replies.", ("E4",), "wrong_metric"),
        ("The link had [[E1.samples]] packets.", ("E1",), "wrong_metric"),
        ("The median SNR was [[E1]] dBm.", ("E1",), "wrong_unit"),
        ("The median SNR was [[E1]]%.", ("E1",), "wrong_unit"),
        # Literal numbers keep their scale, their sign, and their unit.
        ("Node-1 answered 0.25% of requests.", ("E4",), "unsupported_number"),
        ("Node-1 answered 25 of the requests.", ("E4",), "unsupported_number"),
        ("The signed change was 7.25 dB.", ("E3",), "wrong_metric"),
        ("The median was 7.25 MHz.", ("E1",), "wrong_unit"),
        ("There were 40 outages.", ("E1",), "wrong_unit"),
        ("There were two replies.", ("E4",), "unsupported_number"),
        ("There were zero replies.", ("E4",), "unsupported_number"),
        ("Only one sample arrived.", ("E1",), "unsupported_number"),
        ("Three requests were sent to Node-1.", ("E4",), "wrong_metric"),
        ("Node-1 sent no replies.", ("E4",), "unsupported_number"),
        ("There were no replies to the requests.", ("E4",), "unsupported_number"),
        ("Node-1 never replied.", ("E4",), "unsupported_number"),
        ("The median SNR was [[E1]], as shown in E999.", ("E1",), "unknown_evidence"),
        ("The median SNR was [[E1]] [E999].", ("E1",), "unknown_evidence"),
        # Directions and absence.
        ("Node-1 received a packet sent by Node-2.", ("E1",), "wrong_direction"),
        ("Packets from Node-2 reached Node-1.", ("E1",), "wrong_direction"),
        ("The link works in both directions.", ("E1",), "wrong_direction"),
        ("No measurements were recorded from Node-1 to Node-2.", ("E1",), "wrong_absence"),
        ("Node-2 never heard Node-1.", ("E1",), "wrong_absence"),
        ("The median rose from [[E1]] to [[E2]].", ("E1", "E2"), "wrong_change"),
        ("The median did not fall.", ("E3",), "wrong_change"),
        # A period excludes its end, and another result proves nothing about this value.
        ("On December 22 the median was [[E1]].", ("E1",), "wrong_time"),
        ("On December 21 the median was [[E2]].", ("E1", "E2"), "wrong_time"),
        ("At 01:00 the median was 2 dB.", ("E8",), "wrong_time"),
        ("From 00:00 to 03:00 the median was 8 dB.", ("E8",), "wrong_time"),
        ("The median was 8 dB at 02:00 and 2 dB at 00:00.", ("E8",), "wrong_time"),
        ("The busiest hour was 00:00 local time.", ("E1",), "wrong_time"),
        # A denial of something else.
        ("No doubt rain caused the change of [[E3]].", ("E3",), "causal_claim"),
        ("No doubt the link went offline.", ("E6",), "absence_is_not_outage"),
        ("The wind is not known, but rain caused the change.", ("E3",), "causal_claim"),
        ("With no record of wind, rain caused the change.", ("E3",), "causal_claim"),
        ("Rain caused the change, although other reasons are possible.", ("E3",), "causal_claim"),
        ("The records show no wind and rain caused the change.", ("E3",), "causal_claim"),
        ("Rain weakened the link.", ("E3",), "causal_claim"),
        ("There is no other explanation than rain.", ("E3",), "causal_claim"),
        ("There is no reason other than rain.", ("E3",), "causal_claim"),
        ("Rain is the only explanation.", ("E3",), "causal_claim"),
        ("The only possible cause is rain.", ("E3",), "causal_claim"),
        ("Nothing but rain explains the drop.", ("E3",), "causal_claim"),
        # Actions in any verb.
        ("I activated the alert for Node-1.", ("E1",), "claimed_action"),
        ("I've switched the alert for Node-1 to active.", ("E1",), "claimed_action"),
        ("We turned on a rule for Node-1.", ("E1",), "claimed_action"),
        ("BunnyUI scheduled a traceroute to Node-1.", ("E1",), "claimed_action"),
        ("BunnyUI will now notify you.", ("E1",), "claimed_action"),
        ("The message was sent to Node-1.", ("E1",), "claimed_action"),
        ("An alert was delivered.", ("E1",), "claimed_action"),
        ("The command has been sent to Node-1.", ("E1",), "claimed_action"),
        ("Requests were sent to Node-1.", ("E1",), "claimed_action"),
        ("The message was sent to Node-1.", ("E4",), "claimed_action"),
        ("The alert for Node-1 was created.", ("E1",), "claimed_action"),
        ("You will be notified about Node-1.", ("E1",), "claimed_action"),
    ],
)
def test_one_wrong_part_refuses_the_answer(text: str, cited: tuple[str, ...], code: str) -> None:
    assert code in codes(answer(text, *cited))


def test_a_possible_cause_is_only_a_hypothesis() -> None:
    for text in (
        "Rain or wet equipment may be one reason for the change of [[E3]].",
        "Rain may have weakened the link.",
        "Rain may have caused the change of [[E3]].",
    ):
        assert codes(answer(text, "E3", kind="hypothesis")) == set()
    text = "Rain may have caused the change of [[E3]]."
    assert codes(answer(text, "E3", kind="association")) == {"causal_claim"}
    certain = "Rain caused the change of [[E3]]."
    assert codes(answer(certain, "E3", kind="hypothesis")) == {"causal_claim"}
    value = answer(text, "E3", kind="hypothesis")
    value["findings"][0]["would_help"] = ""
    assert codes(value) == {"missing_alternative"}


@pytest.mark.parametrize(
    ("question", "asks"),
    [
        ("Is Ridge healthy?", False),
        ("Tell me about the mesh.", False),
        ("What rules out a bad antenna?", False),
        ("Can you create an alert for Node-1?", True),
        ("Tell me when Node-1 goes silent.", True),
        ("Warn me when Node-1 has not been heard for a while.", True),
        ("Do not draft an alert. Just report the link status.", False),
        ("No alerts please, only the state of the link.", False),
        ("What does the alert mean?", False),
        ("Do not alert me when a node goes silent. Which rule exists?", False),
        ("Which rule would show this earlier?", True),
        ("Notify me if the battery is low.", True),
    ],
)
def test_a_draft_needs_a_question_that_asks_for_one(question: str, asks: bool) -> None:
    evidence, aliases, _ = bundle()
    value = answer("The median was [[E1]].", "E1", rule_template="silent-node", rule_node="Node-1")
    drafts = asks_for_rule(question)
    found, problems = check(value, evidence, aliases, {"silent-node"}, drafts=drafts)
    assert found is not None and problems == ()
    assert (found.rule_template, found.rule_node) == (
        ("silent-node", "Node-1") if asks else (None, None)
    )


@pytest.mark.parametrize(
    ("summary", "refused"),
    [
        ("Every node was heard and all links worked.", True),
        ("The mesh is healthy.", True),
        ("Nothing is wrong with the mesh.", True),
        ("It is not known why, but every node was heard.", True),
        ("The draft is ready, and every link worked.", True),
        ("The draft is ready and every link worked.", True),
        ("Here is a draft of a rule for silent nodes and links.", False),
        ("There is insufficient evidence to assess the mesh.", False),
        ("The records do not show whether the mesh is healthy.", False),
        ("BunnyUI cannot say this from its records.", False),
        ("Here is an inactive draft of a rule that you can review.", False),
    ],
)
def test_a_summary_without_evidence_states_nothing_about_the_mesh(
    summary: str, refused: bool
) -> None:
    value = answer("x", summary=summary, evidence=[], findings=[], cannot_conclude="")
    found = {item.code for item in check(value, Evidence(), Aliases(), set())[1]}
    assert found == ({"uncited_summary"} if refused else set())


def test_the_free_sentences_are_checked_too() -> None:
    fine = "The median was [[E1]]."
    for place, text, code in (
        ("summary", "The median fell by 9 dB.", "unsupported_number"),
        ("summary", "Rain caused it.", "causal_claim"),
        ("cannot_conclude", "Node-2 lost 80% of its packets.", "unsupported_number"),
    ):
        assert code in codes(answer(fine, "E1", **{place: text}))
    reversed_link, rise = "Node-2 to Node-1 had [[E1]].", "The median rose by [[E3]]."
    for place in ("summary", "cannot_conclude", "next_steps", "limits", "would_help"):
        for text, code in ((reversed_link, "wrong_direction"), (rise, "wrong_change")):
            value = answer(fine, "E1")
            if place in {"limits", "would_help"}:
                value["findings"][0][place] = text
            else:
                value[place] = [text] if place == "next_steps" else text
            assert codes(value) == {code}, (place, text)
    for short in ("", "No.", "placeholder"):
        assert codes(answer(fine, "E1", summary=short)) == {"short_summary"}
    assert "claimed_action" in codes(answer(fine, "E1", next_steps=["I have enabled a rule."]))
    assert codes(answer(fine, "E1", rule_template="silent-node", rule_node="Node-1")) == set()
    assert "unknown_template" in codes(answer(fine, "E1", rule_template="delete-everything"))
    assert "unknown_alias" in codes(answer(fine, "E1", rule_node="Site-1"))


@pytest.mark.parametrize(
    "value",
    [
        None,
        [],
        {},
        answer("x", "E1", summary=7),
        answer("x", "E1", summary="a" * 601),
        answer("x", "E1", summary="The median fell.\x07"),
        answer("x", "E1", evidence="E1"),
        answer("x", "E1", findings=[{"kind": "observed"}]),
        answer("x", "E1", kind="fact"),
        answer("x", "e1"),
        answer("x", "E1", next_steps=[1]),
    ],
)
def test_any_other_structure_is_refused(value: object) -> None:
    assert codes(value) == {"invalid_structure"}


def test_harmless_differences_of_the_structure_are_read() -> None:
    """Models add fields, send one step as a text, and leave out what is empty."""
    value = answer("The median was\n[[E1]].", "E1", next_steps="Compare another week.")
    del value["rule_node"], value["cannot_conclude"]
    evidence, aliases, _ = bundle()
    found, problems = check(value | {"summary_check": "x"}, evidence, aliases, set())
    assert found is not None and problems == ()
    assert found.next_steps == ("Compare another week.",)
    assert found.findings[0].text == "The median was [[E1]]."


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("They heard [[E9]] from [[E10]].", "They heard 48 packets from 1 node."),
        (
            "They heard [[E9]] packets from [[E10]] active nodes.",
            "They heard 48 packets from 1 active node.",
        ),
        ("Packets: [[E9]].", "Packets: 48."),
        ("These were recorded as [[E9]]. A packet counts once.", None),
        ("From [[E9.time]] there were [[E9]].", "From 2026-12-22T00:00Z there were 48 packets."),
        ("Node-1 was the node behind [[E9]] that day.", None),
        ("In total there were [[E9]], and copies do not count.", None),
        ("The link had [[E1.samples]] on that day.", "The link had 40 samples on that day."),
        ("It typically saw [[E13]] packets by day.", "It typically saw 6 packets per hour by day."),
        ("It typically saw [[E13]].", "It typically saw 6 packets per hour."),
        ("The median was [[E1.value]].", "The median was 7.25 dB."),
        (
            "Node-1 had [[E9]], recorded as one list.",
            "Node-1 had 48 packets, recorded as one list.",
        ),
        ("Collected for [[E11.hours_collecting]].", "Collected for 12 h."),
        (
            "Collected for [[E11.hours_collecting]] hours, or [[E11]]%.",
            "Collected for 12 hours, or 50%.",
        ),
        ("Half of them had [[E12.middle_half]].", "Half of them had 4.5 dB to 8 dB."),
        ("The median rests on [[E1.samples]].", "The median rests on 40 samples."),
        ("There were [[E1.samples]] independent samples.", "There were 40 independent samples."),
        ("It changed by [[E3]] dB.", "It changed by -7.25 dB."),
        ("Answered [[E4.samples]] of [[E4.out_of]].", "Answered 3 of 12."),
        ("The hours are in [[E7]].", "The hours are in E7."),
        ("There were [[E14]] of link evidence.", "There were 0 link directions of link evidence."),
        ("There were [[E14]] links.", "There were 0 links."),
    ],
)
def test_a_value_has_its_unit_or_noun_exactly_once(text: str, expected: str | None) -> None:
    expected = expected or text.replace("[[E9]]", "48 packets")
    evidence, aliases, _ = bundle()
    counts = (
        fact(Metric.LOGICAL_PACKETS, 48.0, AFTER, Subject(), samples=48, derivation="Authored"),
        fact(Metric.NODES_HEARD, 1.0, AFTER, Subject(), samples=48, derivation="Authored"),
        fact(
            Metric.COLLECTION_SHARE,
            0.5,
            AFTER,
            Subject(source_id="roof"),
            samples=12 * 3600,
            denominator=24 * 3600,
            derivation="Authored",
        ),
        fact(
            Metric.SNR_MEDIAN,
            6.0,
            AFTER,
            LINK,
            samples=31,
            spread=(4.5, 8.0),
            derivation="Authored",
        ),
        fact(Metric.TYPICAL_PACKETS, 6.0, AFTER, Subject(), samples=9, derivation="Authored"),
        fact(Metric.LINK_DIRECTIONS, 0.0, AFTER, Subject(), samples=0, derivation="Authored"),
    )
    added = AnalysisResult(
        Tool.SNAPSHOT,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=counts,
    )
    sent = evidence.add(added, aliases)["facts"][2]
    assert (sent["hours_collecting"], "samples" in sent, "out_of" in sent) == (12, False, False)
    assert "".join(part.text for part in parts(text, evidence, aliases, {})) == expected


def test_one_of_a_kind_is_singular_and_a_bare_name_is_a_reference() -> None:
    evidence, aliases = Evidence(), Aliases()
    result = AnalysisResult(
        Tool.SNAPSHOT,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=(
            fact(
                Metric.RESPONSE_RATE,
                1 / 3,
                AFTER,
                Subject(node_id="ridge", evidence="traceroute"),
                samples=1,
                denominator=3,
                derivation="Authored",
            ),
        ),
    )
    evidence.add(result, aliases)
    text = "There were [[E1.samples]] replies out of [[E1.out_of]] requests, as E1 shows."
    found = parts(text, evidence, aliases, {})
    assert "".join(part.text for part in found) == (
        "There were 1 reply out of 3 requests, as E1 shows."
    )
    assert [part.ref for part in found if part.kind == "evidence"] == ["E1", "E1", "E1"]


def test_the_length_of_a_period_is_never_the_time_with_collection() -> None:
    """A source without any known collection must not appear to have collected all day."""
    evidence = Evidence()
    unknown = fact(
        Metric.COLLECTION_SHARE,
        0.0,
        AFTER,
        Subject(source_id="roof"),
        samples=0,
        denominator=24 * 3600,
        derivation="Authored",
    )
    result = AnalysisResult(
        Tool.SNAPSHOT,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=(unknown,),
    )
    evidence.add(result, Aliases())
    item = evidence.items["E1"]
    assert shown(item, "hours_collecting") == "0 h"
    assert shown(item, "out_of") is None
    assert shown(item, "samples") is None


def covered(gap: int) -> tuple[Evidence, Aliases]:
    """One source that stopped for a time, or whose state is unknown for the same time."""
    evidence, aliases = Evidence(), Aliases()
    day = 24 * 3600
    result = AnalysisResult(
        Tool.SNAPSHOT,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=(
            fact(
                Metric.COLLECTION_SHARE,
                0.0,
                AFTER,
                Subject(source_id="roof"),
                samples=0,
                denominator=day,
                derivation="Authored",
            ),
        ),
        coverage=(SourceCoverage("roof", 0, 0, gap, day - gap, 0),),
    )
    evidence.add(result, aliases)
    return evidence, aliases


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("Source-1 did not collect at all on this day.", True),
        ("Source-1 wasn\u2019t collecting.", True),
        ("Source-1 stopped collecting.", True),
        ("There was no collection on that day.", True),
        ("There was no collection record on that day.", False),
        ("Source-1 had no known collection.", False),
        ("It is unknown whether Source-1 stopped collecting.", False),
        ("This does not show that Source-1 stopped collecting.", False),
    ],
)
def test_an_unknown_state_is_not_a_stop(text: str, refused: bool) -> None:
    sent = answer(text, "E1") | {"summary": "The state of Source-1 needs a check."}
    sent["evidence"] = ["E1"]
    unknown, aliases = covered(0)
    problems = {item.code for item in check(sent, unknown, aliases, set())[1]}
    assert ("unknown_is_not_stopped" in problems) == refused


@pytest.mark.parametrize(
    ("text", "later", "earlier", "code"),
    [
        # Each day is given as its hours with collection and its hours with a known stop.
        ("Source-1 stopped collecting.", (0, 1), (24, 0), None),
        ("Source-1 did not collect at all on this day.", (23, 1), (0, 24), "stopped"),
        ("Source-1 did not collect at all on this day.", (0, 24), (24, 0), None),
        ("Source-1 did not collect at all on the earlier day.", (23, 1), (0, 0), "stopped"),
        ("Source-1 did not collect at all on the earlier day.", (24, 0), (0, 24), None),
        ("Source-1 did not collect on December 21.", (0, 24), (24, 0), "stopped"),
        ("Source-1 collected throughout the period.", (24, 0), (0, 0), None),
        ("Source-1 collected throughout the period.", (0, 0), (24, 0), "collected"),
        ("Source-1 collected throughout the period.", (23, 1), (24, 0), "collected"),
        ("Source-1 collected continuously on both days.", (24, 0), (24, 0), None),
        ("Source-1 collected continuously on both days.", (24, 0), (12, 0), "collected"),
        ("Source-1 did not collect throughout the period.", (12, 0), (24, 0), "stopped"),
    ],
)
def test_a_statement_about_collection_fits_its_source_and_period(
    text: str, later: tuple[int, int], earlier: tuple[int, int], code: str | None
) -> None:
    def rows(collecting: int, stopped: int) -> tuple[SourceCoverage, ...]:
        unknown = 24 - collecting - stopped
        return (SourceCoverage("roof", collecting * 3600, 0, stopped * 3600, unknown * 3600, 0),)

    evidence, aliases = Evidence(), Aliases()
    share = fact(
        Metric.COLLECTION_SHARE,
        later[0] / 24,
        AFTER,
        Subject(source_id="roof"),
        samples=later[0] * 3600,
        denominator=24 * 3600,
        derivation="Authored",
    )
    result = AnalysisResult(
        Tool.COMPARE,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        BEFORE,
        WorkspaceFilters(),
        facts=(share,),
        coverage=rows(*later),
        baseline_coverage=rows(*earlier),
    )
    evidence.add(result, aliases)
    sent = answer(text, "E1", summary="The state of Source-1 needs a check.", evidence=["E1"])
    expected = {"stopped": "unknown_is_not_stopped", "collected": "wrong_collection", None: None}
    found = [item.code for item in check(sent, evidence, aliases, set())[1]]
    assert found == [item for item in (expected[code],) if item]


def test_advice_can_name_a_length_of_time_but_no_other_number() -> None:
    advice = {"next_steps": ["Compare another four weeks."]}
    assert codes(answer("The median was [[E1]].", "E1") | advice) == set()
    claim = {"next_steps": ["Check why the median was 9 dB."]}
    assert codes(answer("The median was [[E1]].", "E1") | claim) == {"unsupported_number"}


def test_the_parts_of_an_event_have_the_names_that_a_model_sees() -> None:
    event = change(ChangeKind.COLLECTION_STOPPED, START, LINK, amount=11.0, unit=Unit.HOURS)
    assert (shown(event, "amount"), shown(event, "at")) == ("11 h", "2026-12-21T00:00Z")
    assert shown(event, "value") is None


def test_a_typical_day_has_no_date() -> None:
    hour = TimeRange(START, START + HOUR)
    point = Point(hour.since, hour.until, 6.0, 9)
    series = Series(
        "", Metric.TYPICAL_PACKETS, Unit.PER_HOUR, Subject(), "observed", (point,), "Authored"
    )
    assert shown(series, "time") is None
    assert shown(series, "until") is None


def test_the_reader_sees_names_and_calculated_values() -> None:
    evidence, aliases, _ = bundle()
    names = {("node", "ridge"): "Ridge Top"}
    shown = parts("Node-1 changed by [[E3]], and [[E4]] replied.", evidence, aliases, names)  # pyright: ignore[reportArgumentType]
    assert "".join(part.text for part in shown) == (
        "Ridge Top changed by -7.25 dB, and 25% replied."
    )
    assert [(part.kind, part.ref) for part in shown if part.kind != "text"] == [
        ("node", "ridge"),
        ("evidence", "E3"),
        ("evidence", "E4"),
    ]


def strings(value: object) -> Iterator[str]:
    """List every text of a structure, including its keys."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for item in cast(Mapping[object, object], value).items():
            yield from strings(item)
    elif isinstance(value, (list, tuple)):
        for item in cast(list[object], value):
            yield from strings(item)


def test_a_model_sees_aliases_and_no_stored_id() -> None:
    _, _, shown = bundle()
    texts = set(strings(shown))
    assert not texts & {"ridge", "valley", "roof", "farm", "cell", "provider"}
    assert {"Node-1", "Node-2", "Source-1", "Site-1", "E6"} <= texts
    assert shown["facts"][1]["value"] == 0.0
    assert shown["facts"][2]["from"] == ["E1", "E2"]


def weather_bundle() -> tuple[Evidence, Aliases]:
    """E1 to E3: precipitation as a forecast, as a reanalysis, and one missing link."""
    noon = TimeRange(START + 12 * HOUR, START + 18 * HOUR)
    issued = START + 6 * HOUR
    forecast = WeatherOrigin("provider", "forecast", "model", "cell", issued, START, issued + HOUR)
    analyzed = WeatherOrigin("provider", "reanalysis", "model", "cell", None, START)
    rain = [
        fact(
            Metric.PRECIPITATION,
            value,
            noon,
            SITE,
            samples=6,
            derivation="Authored",
            basis="forecast" if origin.issued_at else "reanalysis",
            weather=origin,
        )
        for value, origin in ((19.2, forecast), (14.0, analyzed))
    ]
    gone = change(ChangeKind.LINK_NOT_SEEN, START, LINK, amount=9.0, unit=Unit.COUNT)
    aliases, evidence = Aliases(), Evidence()
    evidence.add(
        AnalysisResult(
            Tool.WEATHER,
            METHOD_VERSION,
            "0:1",
            noon.until,
            True,
            noon,
            None,
            WorkspaceFilters(),
            facts=tuple(rain),
            events=(gone,),
        ),
        aliases,
    )
    return evidence, aliases


@pytest.mark.parametrize(
    ("text", "cited", "code"),
    [
        ("The forecast shows [[E1]] of precipitation, issued at [[E1.issued]].", "E1", None),
        ("The forecast was issued at 2026-12-21T06:00Z.", "E1", None),
        ("The forecast was issued on December 21 at 06:00 UTC.", "E1", None),
        ("It combines forecasts issued from [[E1.issued]] to [[E1.last_issued]].", "E1", None),
        ("The forecast shows 19.2 mm of precipitation.", "E1", None),
        ("The forecast does not say whether [[E1]] falls as rain.", "E1", None),
        ("The forecast was issued at 2026-12-21T09:00Z.", "E1", "wrong_time"),
        ("The forecast was issued at 12:00.", "E1", "wrong_time"),
        ("The forecast was issued at [[E1.time]].", "E1", "wrong_time"),
        ("The forecast shows [[E1]] of rain.", "E1", "precipitation_is_not_rain"),
        ("The forecast shows 19.2 mm of rain.", "E1", "precipitation_is_not_rain"),
        ("The rain in the forecast came to [[E1]] mm.", "E1", "precipitation_is_not_rain"),
        (
            "It came in the same hours as the rain of the forecast, which gives [[E1]] that day.",
            "E1",
            "precipitation_is_not_rain",
        ),
        (
            "The forecast shows precipitation. The rain comes to 19.2 mm.",
            "E1",
            "precipitation_is_not_rain",
        ),
        (
            "The forecast shows 19.2 mm of precipitation, which can include rain and snow.",
            "E1",
            None,
        ),
        ("The forecast shows rain, and precipitation of [[E1]].", "E1", None),
        ("The forecast shows rain near Site-1.", "E1", None),
        ("The forecast calls for precipitation.", "E3", "wrong_kind"),
        ("The forecast calls for precipitation.", "E2", "wrong_kind"),
        ("It was issued at [[E2.issued]].", "E2", "placeholder_without_value"),
    ],
)
def test_a_forecast_is_named_as_what_it_is(text: str, cited: str, code: str | None) -> None:
    evidence, aliases = weather_bundle()
    sent = answer(text, cited, kind="forecast_context", evidence=["E1"])
    sent["summary"] = "The forecast covers one afternoon at Site-1."
    found = {item.code for item in check(sent, evidence, aliases, set())[1]}
    assert (code in found) if code else not found


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("The link was observed and then not observed.", True),
        ("The link disappeared.", True),
        ("The records do not show that the link disappeared.", False),
        ("The link had [[E1.samples]], so it was received on that day.", False),
    ],
)
def test_only_an_event_shows_that_a_link_disappeared(text: str, refused: bool) -> None:
    evidence, aliases, _ = bundle()
    del evidence.items["E6"]
    found = {item.code for item in check(answer(text, "E1"), evidence, aliases, set())[1]}
    assert found == ({"wrong_absence"} if refused else set())


@pytest.mark.parametrize(
    ("values", "collecting", "refused"),
    [
        ((6.0, 6.0, None), 3, False),
        # The source may have missed the packets of the last hour.
        ((6.0, 6.0, None), 2, True),
        ((None, 6.0, 6.0), 3, True),
    ],
)
def test_a_series_that_ends_in_collected_hours_shows_that_a_link_disappeared(
    values: tuple[float | None, ...], collecting: int, refused: bool
) -> None:
    window = TimeRange(START, START + 3 * HOUR)
    points = tuple(
        Point(START + n * HOUR, START + (n + 1) * HOUR, value, 0 if value is None else 3)
        for n, value in enumerate(values)
    )
    series = Series("", Metric.SNR_MEDIAN, Unit.DECIBEL, LINK, "observed", points, "Authored")
    unknown = (3 - collecting) * 3600
    result = AnalysisResult(
        Tool.LINK_HISTORY,
        METHOD_VERSION,
        "0:1",
        window.until,
        True,
        window,
        None,
        WorkspaceFilters(),
        series=(series,),
        coverage=(SourceCoverage("roof", collecting * 3600, 0, 0, unknown, 0),),
    )
    evidence, aliases = Evidence(), Aliases()
    evidence.add(result, aliases)
    value = answer("The link was observed and then not observed.", "E1", evidence=["E1"])
    value["summary"] = "The link from Node-1 to Node-2 was received."
    found = {item.code for item in check(value, evidence, aliases, set())[1]}
    assert found == ({"wrong_absence"} if refused else set())


@pytest.mark.parametrize(
    ("text", "refused"),
    [
        ("No packets were received.", True),
        ("There were no receptions on that day.", True),
        ("Source-1 recorded no packets at all.", True),
        ("There were no receptions after 18:00.", False),
        ("Node-1 sent no packets.", False),
        ("No packets came from other nodes.", False),
        ("No packets were lost, as far as the records show.", False),
    ],
)
def test_nothing_is_not_said_of_what_was_counted(text: str, refused: bool) -> None:
    evidence, aliases = Evidence(), Aliases()
    aliases.of("source", "roof")
    aliases.of("node", "ridge")
    counted = [
        fact(metric, 48.0, AFTER, Subject(), samples=48, derivation="Authored")
        for metric in (Metric.LOGICAL_PACKETS, Metric.RECEPTIONS)
    ]
    result = AnalysisResult(
        Tool.SNAPSHOT,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=tuple(counted),
    )
    evidence.add(result, aliases)
    value = answer(text, "E1", "E2", evidence=["E1"])
    value["summary"] = "The sources counted [[E1]]."
    found = {item.code for item in check(value, evidence, aliases, set())[1]}
    assert ("unsupported_number" in found) == refused


BACK = Subject(source_id="roof", transmitter="valley", receiver="ridge", reporter="ridge")


def measured(metric: Metric, value: float, window: TimeRange = AFTER, **changes: Any) -> Fact:
    values: dict[str, Any] = {"subject": LINK, "samples": 40, "derivation": "Authored"} | changes
    return fact(metric, value, window, values.pop("subject"), **values)


def hourly(value: Callable[[int], float | None]) -> Series:
    """Two days of one link, with a value for each hour."""
    points = tuple(
        Point(START + n * HOUR, START + (n + 1) * HOUR, value(n), 3 if value(n) else 0)
        for n in range(48)
    )
    return Series("", Metric.SNR_MEDIAN, Unit.DECIBEL, LINK, "observed", points, "Authored")


def refusals(text: str, kind: str = "observed", **results: Any) -> set[str]:
    """Check one sentence that cites everything that a comparison of two days returned."""
    evidence, aliases = Evidence(), Aliases()
    for node in ("ridge", "valley", "lake"):
        aliases.of("node", node)
    aliases.of("source", "roof")
    result = AnalysisResult(
        Tool.COMPARE,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        BEFORE,
        WorkspaceFilters(),
        **results,
    )
    evidence.add(result, aliases)
    value = answer(text, *evidence.items, kind=kind, evidence=[], next_steps=[])
    value["summary"] = "The cause is not known."
    return {item.code for item in check(value, evidence, aliases, set())[1]}


def expected(code: str | None) -> set[str]:
    return {code} if code else set()


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("The median SNR was 2 dB on December 22 at 10:00 UTC.", None),
        ("The median SNR was 2 dB at 2026-12-22T10:00Z.", None),
        ("On December 21 the median SNR was 8 dB at 10:00 and 5 dB at 12:00.", None),
        ("It was 8 dB on December 21 at 10:00 and 2 dB on December 22 at 10:00.", None),
        ("The median SNR was 5 dB from 2026-12-21T11:00Z to 2026-12-21T14:00Z.", None),
        ("The median SNR was 8 dB on December 22 at 10:00 UTC.", "wrong_time"),
        ("The median SNR was 8 dB on December 22.", "wrong_time"),
        ("The median SNR was 8 dB at 2026-12-22T10:00Z.", "wrong_time"),
        ("It was 2 dB on December 21 at 10:00 and 8 dB on December 22 at 10:00.", "wrong_time"),
    ],
)
def test_a_value_of_a_series_belongs_to_its_day_and_hour(text: str, code: str | None) -> None:
    series = hourly(lambda n: {10: 8.0, 34: 2.0}.get(n, 5.0))
    assert refusals(text, series=(series,)) == expected(code)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("On December 21 the median SNR was [[E1]] and on December 22 it was [[E2]].", None),
        (
            "On December 22 the median SNR was [[E1]] and on December 21 it was [[E2]].",
            "wrong_time",
        ),
    ],
)
def test_each_date_belongs_to_the_value_beside_it(text: str, code: str | None) -> None:
    facts = (measured(Metric.SNR_MEDIAN, 7.0, BEFORE), measured(Metric.SNR_MEDIAN, 8.0))
    assert refusals(text, facts=facts) == expected(code)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Node-1 to Node-2 had [[E1]] and Node-2 to Node-1 had [[E2]].", None),
        ("Node-1 to Node-2 had 8 dB and Node-2 to Node-1 had 2 dB.", None),
        ("It was [[E1]] from Node-1 to Node-2 and [[E2]] from Node-2 to Node-1.", None),
        ("Node-1 to Node-2 had [[E1]], against [[E2]] in the other direction.", None),
        ("Node-1 to Node-2 had [[E2]] and Node-2 to Node-1 had [[E1]].", "wrong_direction"),
        ("Node-1 to Node-2 had 2 dB and Node-2 to Node-1 had 8 dB.", "wrong_direction"),
        (
            "It was [[E2]] from Node-1 to Node-2 and [[E1]] from Node-2 to Node-1.",
            "wrong_direction",
        ),
        ("The records do not show that Node-2 never heard Node-1.", None),
        ("Node-2 never heard Node-1.", "wrong_absence"),
    ],
)
def test_each_direction_has_its_own_value(text: str, code: str | None) -> None:
    facts = (measured(Metric.SNR_MEDIAN, 8.0), measured(Metric.SNR_MEDIAN, 2.0, subject=BACK))
    assert refusals(text, facts=facts) == expected(code)


@pytest.mark.parametrize(
    ("text", "kind", "last", "code"),
    [
        ("The link disappeared.", ChangeKind.NODE_NOT_HEARD, 5.0, "wrong_absence"),
        ("The link disappeared.", ChangeKind.NODE_NOT_HEARD, None, None),
        ("The link disappeared.", ChangeKind.LINK_NOT_SEEN, 5.0, None),
        ("Node-3 was no longer heard.", ChangeKind.NODE_NOT_HEARD, 5.0, None),
        ("Node-1 was no longer heard.", ChangeKind.NODE_NOT_HEARD, 5.0, "wrong_absence"),
    ],
)
def test_a_disappearance_needs_a_record_of_the_same_subject(
    text: str, kind: ChangeKind, last: float | None, code: str | None
) -> None:
    subject = LINK if kind is ChangeKind.LINK_NOT_SEEN else Subject(node_id="lake")
    gone = change(kind, START, subject, amount=9.0, unit=Unit.COUNT)
    series = hourly(lambda n: 5.0 if n < 40 else last)
    whole = (SourceCoverage("roof", 24 * 3600, 0, 0, 0, 0),)
    found = refusals(text, events=(gone,), series=(series,), coverage=whole)
    assert found == expected(code)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("The median SNR rose by [[E1]].", "wrong_change"),
        ("The median SNR fell by [[E1]].", "wrong_change"),
        ("The median SNR did not rise or fall.", None),
        ("The median SNR changed by [[E1]].", None),
    ],
)
def test_no_change_is_neither_a_rise_nor_a_fall(text: str, code: str | None) -> None:
    assert refusals(text, facts=(measured(Metric.SNR_CHANGE, 0.0),)) == expected(code)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Source-1 stopped collecting in the later period.", None),
        ("Source-1 stopped collecting for [[E1]].", None),
        ("Source-1 was offline for [[E1]].", None),
        ("Source-1 stopped collecting in the earlier period.", "unknown_is_not_stopped"),
        ("The mesh went offline.", "absence_is_not_outage"),
    ],
)
def test_a_stop_belongs_to_its_source_and_period(text: str, code: str | None) -> None:
    stop = change(
        ChangeKind.COLLECTION_STOPPED,
        AFTER.since + HOUR,
        Subject(source_id="roof"),
        amount=5.0,
        unit=Unit.HOURS,
    )
    later = (SourceCoverage("roof", 19 * 3600, 0, 5 * 3600, 0, 0),)
    earlier = (SourceCoverage("roof", 24 * 3600, 0, 0, 0, 0),)
    found = refusals(text, events=(stop,), coverage=later, baseline_coverage=earlier)
    assert found == expected(code)


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("The forecast gave [[E1]], issued at 00:00.", None),
        ("The forecast gave [[E2]]. It was issued at 06:00.", None),
        ("They gave [[E1]], issued at 00:00, and [[E2]], issued at 06:00.", None),
        ("The forecasts were issued at 00:00 and 06:00.", None),
        ("The reanalysis gave 19.2 mm of precipitation.", None),
        ("The forecast gave [[E1]], against [[E3]] of precipitation in the reanalysis.", None),
        ("The forecast gave [[E1]], issued at [[E2.issued]].", "wrong_time"),
        ("The forecast gave [[E1]]. It was issued at 06:00.", "wrong_time"),
        ("They gave [[E1]], issued at 06:00, and [[E2]], issued at 00:00.", "wrong_time"),
        ("The forecast gave 19.2 mm of precipitation.", "wrong_kind"),
    ],
)
def test_a_weather_value_keeps_its_product_and_issue_time(text: str, code: str | None) -> None:
    def weather(metric: Metric, value: float, issued: datetime | None) -> Fact:
        product = "forecast" if issued else "reanalysis"
        origin = WeatherOrigin("provider", product, "model", "cell", issued, START)
        return measured(metric, value, subject=SITE, basis=product, weather=origin)

    facts = (
        weather(Metric.TEMPERATURE, 7.0, START),
        weather(Metric.TEMPERATURE, 9.0, START + 6 * HOUR),
        weather(Metric.PRECIPITATION, 19.2, None),
    )
    assert refusals(text, kind="association", facts=facts) == expected(code)


def test_a_model_sees_a_setup_number_that_supports_no_value() -> None:
    evidence = Evidence()
    result = AnalysisResult(
        Tool.LINK_HISTORY,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=(measured(Metric.SNR_MEDIAN, 8.0, subject=replace(LINK, setup=2)),),
    )
    assert evidence.add(result, Aliases())["facts"][0]["about"]["setup"] == 2
    facts = result.facts
    assert refusals("The median SNR was 2 dB.", facts=facts) == {"unsupported_number"}


def test_a_point_that_the_model_never_received_supports_nothing() -> None:
    hours = [TimeRange(START + n * HOUR, START + (n + 1) * HOUR) for n in range(MODEL_POINTS + 2)]
    points = tuple(
        Point(hour.since, hour.until, 9.0 if n < 2 else 5.0, 3) for n, hour in enumerate(hours)
    )
    series = Series("", Metric.SNR_MEDIAN, Unit.DECIBEL, LINK, "observed", points, "Authored")
    evidence, aliases = Evidence(), Aliases()
    result = AnalysisResult(
        Tool.LINK_HISTORY,
        METHOD_VERSION,
        "0:1",
        hours[-1].until,
        True,
        TimeRange(START, hours[-1].until),
        None,
        WorkspaceFilters(),
        series=(series,),
    )
    sent = evidence.add(result, aliases)["series"][0]
    assert (len(sent["values"]), sent["earlier_points"]) == (MODEL_POINTS, 2)
    assert sent["first_point_since"] == "2026-12-21T02:00Z"

    hidden = answer("The median was 5 dB at 2026-12-21T01:00Z.", "E1", evidence=["E1"])
    hidden["summary"] = "The link from Node-1 to Node-2 was received."
    assert {item.code for item in check(hidden, evidence, aliases, set())[1]} == {"wrong_time"}

    early = answer("The median was 9 dB.", "E1", evidence=["E1"])
    early["summary"] = "The link from Node-1 to Node-2 was received."
    found = {item.code for item in check(early, evidence, aliases, set())[1]}
    assert found == {"unsupported_number"}
    # After a tool call that repeats the series with all of its points, the value is known.
    assert "earlier_points" not in evidence.again(["E1"], aliases)["series"][0]
    assert check(early, evidence, aliases, set())[1] == ()


def rates(count: int) -> list[Fact]:
    """The rate of many sources in two periods, with their changes."""
    found: list[Fact] = []
    for number in range(count):
        subject = Subject(source_id=f"source-{number}")
        pair = [
            fact(
                Metric.RECEPTION_RATE,
                value,
                window,
                subject,
                samples=9,
                denominator=3600,
                derivation="Authored",
            )
            for value, window in ((number + 1.0, BEFORE), (number + 2.0, AFTER))
        ]
        found += [
            *pair,
            fact(
                Metric.RECEPTION_RATE_CHANGE,
                1.0,
                TimeRange(START, AFTER.until),
                subject,
                samples=18,
                derivation="Authored",
                parents=pair,
            ),
        ]
    return found


def test_a_long_result_keeps_each_family_and_the_values_of_a_change() -> None:
    first = fact(Metric.SNR_MEDIAN, 7.0, BEFORE, LINK, samples=40, derivation="Authored")
    second = fact(Metric.SNR_MEDIAN, 3.0, AFTER, LINK, samples=40, derivation="Authored")
    whole = TimeRange(START, AFTER.until)
    delta = fact(
        Metric.SNR_CHANGE,
        -4.0,
        whole,
        LINK,
        samples=80,
        derivation="Authored",
        parents=(first, second),
    )
    result = AnalysisResult(
        Tool.COMPARE,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        BEFORE,
        WorkspaceFilters(),
        facts=(*rates(20), first, second, delta),
    )
    sent = Evidence().add(result, Aliases())
    assert len(sent["facts"]) <= MODEL_FACTS
    assert sent["not_listed"] == {"facts": 63 - len(sent["facts"])}
    names = {item["id"] for item in sent["facts"]}
    changes = [item for item in sent["facts"] if "from" in item]
    assert "Change of the median SNR" in {item["metric"] for item in changes}
    assert all(len(item["from"]) == 2 and names >= set(item["from"]) for item in changes)


def test_each_cut_section_says_how_much_it_leaves_out() -> None:
    rows = tuple(SourceCoverage(f"source-{n}", 3600, 0, 0, 0, 0) for n in range(MODEL_SOURCES + 3))
    left_out = tuple(
        Exclusion(ExclusionReason.NO_COLLECTION, Subject(source_id=f"source-{n}"))
        for n in range(MODEL_EXCLUSIONS + 1)
    )
    result = AnalysisResult(
        Tool.COMPARE,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        BEFORE,
        WorkspaceFilters(),
        exclusions=left_out,
        coverage=rows,
        baseline_coverage=rows[:-1],
    )
    evidence = Evidence()
    sent = evidence.add(result, Aliases())
    assert sent["not_listed"] == {"left_out": 1, "collection": 3, "earlier_collection": 2}
    assert (len(sent["collection"]), len(sent["left_out"])) == (MODEL_SOURCES, MODEL_EXCLUSIONS)
    assert "list_was_cut" not in sent
    assert evidence.results[0].truncated


def test_the_hours_of_a_pattern_are_named_as_utc() -> None:
    hour = fact(
        Metric.TYPICAL_PACKETS,
        6.0,
        AFTER,
        Subject(),
        samples=9,
        derivation="Authored",
        slot="18:00",
    )
    points = tuple(
        Point(START + n * HOUR, START + (n + 1) * HOUR, float(n == 18), 9) for n in range(24)
    )
    day = Series(
        "", Metric.TYPICAL_PACKETS, Unit.PER_HOUR, Subject(), "observed", points, "Authored"
    )
    evidence = Evidence()
    result = AnalysisResult(
        Tool.PATTERNS,
        METHOD_VERSION,
        "0:1",
        AFTER.until,
        True,
        AFTER,
        None,
        WorkspaceFilters(),
        facts=(hour,),
        series=(day,),
    )
    sent = evidence.add(result, Aliases())
    assert sent["facts"][0]["utc_hour"] == "18:00"
    assert sent["series"][0]["first_utc_hour"] == "00:00"
    for text, expected in (
        ("The hour from 18:00 UTC had [[E1]].", set[str]()),
        ("The hour from 18:00 had [[E1]]. This is UTC and not local time.", set[str]()),
        ("The hour from 18:00 local time had [[E1]].", {"wrong_time"}),
        ("The hour from 17:00 had [[E1]].", {"wrong_time"}),
    ):
        value = answer(text, "E1", evidence=["E1"])
        value["summary"] = "One hour had more packets than the others."
        assert {item.code for item in check(value, evidence, Aliases(), set())[1]} == expected


@pytest.mark.parametrize("arguments", ['{"node": NaN}', '{"node": 1e999}', '{"node": -Infinity}'])
def test_arguments_that_no_request_can_repeat_are_unusable(arguments: str) -> None:
    message = {"tool_calls": [{"function": {"name": "get_evidence", "arguments": arguments}}]}
    assert [call.arguments for call in read_calls(message)] == [None]


def test_a_request_can_offer_only_the_answer() -> None:
    first = encode(first_request(next(iter(MODELS.values())), {"question": "Is it healthy?"}))
    assert offered(first) > {SUBMIT, "compare_periods"}
    repair = next_request(first, [], [], "Submit it.", only_answer=True)
    assert offered(encode(repair)) == {SUBMIT}
    assert not {"compare_periods", "get_evidence"} & set(texts(repair))


WHOLE_DAY = {"since": None, "until": None}
# The comparison names both ends of the link, and its history has the median SNR.
COMPARED = (
    "compare_periods",
    {**WHOLE_DAY, "earlier_since": None, "earlier_until": None, "node": None},
)
HISTORY = ("get_link_history", {"transmitter": "Node-1", "receiver": "Node-2", **WHOLE_DAY})


@pytest.mark.parametrize(
    ("place", "text", "code"),
    [
        ("text", "The sources counted [[Packets]].", None),
        ("text", "The sources counted [[Receptions]] different packets.", "wrong_metric"),
        ("text", "Source-1 collected for 1% of the time: [[Time with collection]].", "scale"),
        ("text", "On August 9 the median SNR was [[Median SNR]].", "wrong_time"),
        ("text", "The median SNR was [[Median SNR]], as E399 shows.", "unknown_evidence"),
        ("text", "The median SNR was [[Median SNR]].", None),
        ("text", "The median RSSI was [[Median SNR]].", "wrong_metric"),
        ("text", "The median SNR was [[Median SNR]] MHz.", "wrong_unit"),
        ("text", "The median SNR was [[Median SNR.samples]].", "wrong_metric"),
        ("text", "The median SNR was [[Median SNR]] from [[Median SNR.samples]] samples.", None),
        ("limits", "Node-2 to Node-1 had [[Median SNR]].", "wrong_direction"),
        ("limits", "Node-1 to Node-2 had [[Median SNR]].", None),
        ("text", "No doubt rain caused the median SNR of [[Median SNR]].", "causal_claim"),
        ("text", "Rain caused the drop and the wind is unknown.", "causal_claim"),
        ("text", "What caused the drop is unknown.", None),
        ("text", "Rain at that hour caused it, but the wind is not known.", "causal_claim"),
        ("text", "The records do not show whether rain caused a change.", None),
        ("text", "No doubt the link went offline.", "absence_is_not_outage"),
        ("text", "I activated the alert for Node-1.", "claimed_action"),
    ],
)
def test_a_false_answer_never_ends_a_run_as_completed(
    desk: Desk, place: str, text: str, code: str | None
) -> None:
    """Correct values and valid names do not help when the sentence uses them wrongly."""

    def submit(request: dict[str, Any]) -> Reply:
        listed = [json.loads(request["messages"][1]["content"])["overview"][0]]
        listed += [
            json.loads(item["content"]) for item in request["messages"] if item["role"] == "tool"
        ]
        names: dict[str, str] = {}
        for item in (item for result in listed for item in result.get("facts", ())):
            names.setdefault(item["metric"], item["id"])
        written = text
        for metric, name in names.items():
            written = written.replace(f"[[{metric}]]", f"[[{name}]]")
            written = written.replace(f"[[{metric}.", f"[[{name}.")
        snr = names["Median SNR"]
        finding = {
            "kind": "observed",
            "text": f"The median SNR from Node-1 to Node-2 was [[{snr}]].",
            "evidence": [snr, names["Time with collection"]],
            "limits": "",
            "would_help": "",
        }
        return answered(findings=[finding | {place: written}])

    desk.provider.replies = [called(COMPARED), called(HISTORY), submit, submit]
    ended = desk.finish(desk.start())
    if code is None:
        assert (ended.state, ended.code) == (RunState.COMPLETED, None), ended.problems
        return
    assert (ended.state, ended.code) == (RunState.INCOMPLETE, "analysis_answer_refused")
    assert ended.answer is None
    assert ({"scale": "unsupported_number"}.get(code, code)) in ended.problems
    # The correction can only be another answer.
    assert offered(desk.provider.seen[-1]) == {SUBMIT}
