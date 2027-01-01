"""Find the stored text and omissions for a saved conversation summary."""

from datetime import datetime
from typing import Any

from bunnyui.domain.analysis import AnalysisError
from bunnyui.domain.analysis_codec import from_json, to_json
from bunnyui.domain.analysis_runs import MODELS, TurnState
from bunnyui.domain.outbound import ALIAS, Catalog, OutboundRefused
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.domain.summaries import (
    MAX_REQUESTS,
    PreparedSummary,
    PreparedSummaryRequest,
    SummaryDefinition,
    SummaryKind,
    SummaryState,
    SummaryWork,
)
from bunnyui.domain.summary_answers import summary_points
from bunnyui.domain.summary_payload import SummaryMessage, conversation_request
from bunnyui.storage.analysis_names import read_names
from bunnyui.storage.database import Database
from bunnyui.storage.message_tables import MessageRetentionRow
from bunnyui.storage.summary_candidates import (
    candidates,
    coverage,
    sample,
    tapbacks,
    unambiguous_packets,
)
from bunnyui.storage.summary_tables import (
    SummaryMessageRow,
    SummaryRequestRow,
    SummaryRunRow,
    SummaryScheduleRow,
)
from sqlalchemy import select


def read_conversations(database: Database, work: SummaryWork, now: datetime) -> PreparedSummary:
    """Prepare one isolated request per conversation, all from one consistent snapshot."""
    definition = work.schedule.definition
    if definition.kind is SummaryKind.HEALTH:
        raise AnalysisError("invalid_conversation_summary_scope")
    sequences = dict(work.period.sequences)
    requests: list[PreparedSummaryRequest] = []
    too_many = unsafe = 0
    with database.session("REPEATABLE READ") as session:
        cutoff = session.get_one(MessageRetentionRow, 1).cutoff(now)
        pending = candidates(session, work, cutoff)
        conversations = coverage(session, pending)
        if not conversations:
            return PreparedSummary((), sequences)
        not_stored, too_many = int(conversations[0].missing), int(conversations[0].total)
        catalog = Catalog(read_names(session))
        for row in conversations:
            id = row.conversation_id
            if len(requests) >= MAX_REQUESTS:
                break
            sequences[id] = row.sequence
            if not row.stored:
                continue
            rows = sample(session, pending, id)
            packets = unambiguous_packets(
                session,
                id,
                {message.packet_id for message, _, _, _ in rows if message.packet_id is not None},
            )
            reactions = tapbacks(session, pending, id, packets)
            by_packet = {
                message.packet_id: (earliest_at, message.id)
                for message, _, _, earliest_at in rows
                if message.packet_id is not None and message.packet_id in packets
            }
            selected: list[SummaryMessage] = []
            for message, body, at, _ in rows:
                native = mesh_node_id(message.network_id, node_number(message.sender_id))
                replied = by_packet.get(message.reply_to) if message.reply_to is not None else None
                selected.append(
                    SummaryMessage(
                        message.id,
                        native,
                        at,
                        body,
                        reply_to=replied[1]
                        if replied is not None and replied < (at, message.id)
                        else None,
                        tapbacks=reactions.get(message.packet_id, 0)
                        if message.packet_id is not None
                        else 0,
                    )
                )
            too_many -= len(selected)
            try:
                request = conversation_request(MODELS[work.model], selected, catalog)
            except OutboundRefused:
                unsafe += len(selected)
                continue
            too_many += request.too_many
            unsafe += request.unsafe
            if request.request is not None:
                requests.append(request.request)
    return PreparedSummary(tuple(requests), sequences, not_stored, too_many, unsafe)


def check_conversation_replies(
    database: Database, id: str
) -> tuple[dict[str, Any] | None, str | None]:
    with database.session("REPEATABLE READ") as session:
        run = session.get(SummaryRunRow, id)
        if run is None or run.state != SummaryState.WORKING:
            return None, None
        schedule = session.get_one(SummaryScheduleRow, run.schedule_id)
        definition = from_json(SummaryDefinition, schedule.definition)
        if definition.kind is SummaryKind.HEALTH:
            raise AnalysisError("invalid_conversation_summary_scope")
        catalog = Catalog(read_names(session))
        sections: list[dict[str, Any]] = []
        code: str | None = None
        requests = session.scalars(
            select(SummaryRequestRow)
            .where(
                SummaryRequestRow.run_id == id,
                SummaryRequestRow.state == TurnState.ANSWERED,
            )
            .order_by(SummaryRequestRow.number)
        ).all()
        for request in requests:
            if request.reply is None:
                code = "invalid_summary_reply"
                continue
            ids = session.scalars(
                select(SummaryMessageRow.message_id)
                .where(
                    SummaryMessageRow.run_id == id,
                    SummaryMessageRow.request_number == request.number,
                )
                .order_by(SummaryMessageRow.position)
            ).all()
            try:
                points = summary_points(
                    request.reply,
                    ids,
                    catalog,
                    known_aliases=frozenset(ALIAS.findall(request.payload)),
                )
            except AnalysisError as error:
                code = error.code
                continue
            except OutboundRefused:
                code = "invalid_summary_reply"
                continue
            if definition.open_questions_only:
                points = tuple(point for point in points if point.kind == "question")
            sections.append({"messages": list(ids), "points": to_json(points)})
        return ({"sections": sections} if sections else None), code
