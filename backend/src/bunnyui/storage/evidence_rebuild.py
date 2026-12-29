"""Derive every evidence fact again from stored records, one resumable page at a time.

Each page records how far it came in the transaction that writes its facts. An interrupted
rebuild therefore continues after its last committed page, and a repeated page changes
nothing. The projector can run between pages: it keeps the packets that it touches
correct, and the rebuild reaches the same facts for them.
"""

from collections.abc import Callable

from bunnyui.storage.database import Database
from bunnyui.storage.evidence_projection import (
    PACKET_PAGE,
    history_copies,
    install_fixture_evidence,
    sync_packet_evidence,
)
from bunnyui.storage.evidence_tables import EVIDENCE_VERSION, EvidenceState
from bunnyui.storage.ingest_tables import LogicalPacketRow, ObservationHistoryRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.replay import ReplayLink, ReplayPacket, ReplayReception, decode_replay
from sqlalchemy import select, text
from sqlalchemy.orm import Session

MAX_PAGE = 1000
START = ""
# Processes one page after a cursor, and returns the next cursor or None at the end.
type Stage = Callable[[Session, str, int], str | None]


def evidence_ready(session: Session) -> bool:
    """Report whether the stored facts are complete and follow the current rules."""
    state = session.execute(
        select(EvidenceState.version, EvidenceState.ready).where(EvidenceState.id == 1)
    ).one_or_none()
    return state is not None and state.ready and state.version == EVIDENCE_VERSION


def restart_evidence(session: Session) -> None:
    """Discard every fact, and mark the evidence incomplete until a rebuild finishes."""
    _exclude_projector(session)
    _reset(session, _locked_state(session))


def rebuild_evidence(session: Session, page_size: int = PACKET_PAGE) -> None:
    """Finish the rebuild inside the caller's transaction."""
    while advance_evidence(session, page_size):
        pass


def resume_evidence(database: Database, page_size: int = PACKET_PAGE) -> None:
    """Finish the rebuild in short transactions, continuing after the last committed page."""
    with database.session() as session:
        if evidence_ready(session):
            return
    unfinished = True
    while unfinished:
        with database.session() as session:
            unfinished = advance_evidence(session, page_size)


def advance_evidence(session: Session, page_size: int = PACKET_PAGE) -> bool:
    """Process one page, and report whether any work can remain."""
    if not 1 <= page_size <= MAX_PAGE:
        raise ValueError(f"evidence page size must be between 1 and {MAX_PAGE}")
    _exclude_projector(session)
    state = _locked_state(session)
    if state.version != EVIDENCE_VERSION:
        _reset(session, state)
    if state.ready:
        return False
    cursor = STAGES[state.stage](session, state.cursor, page_size)
    if cursor is not None:
        state.cursor = cursor
    else:
        following = list(STAGES)[list(STAGES).index(state.stage) + 1 :]
        state.cursor, state.ready = START, not following
        state.stage = following[0] if following else state.stage
    session.flush()
    return not state.ready


def _exclude_projector(session: Session) -> None:
    """Take the row that the projector locks first in every batch, so none runs meanwhile."""
    session.execute(select(RuntimeState.id).where(RuntimeState.id == 1).with_for_update())


def _locked_state(session: Session) -> EvidenceState:
    state = session.get(EvidenceState, 1, with_for_update=True)
    if state is None:
        raise RuntimeError("evidence state is missing")
    return state


def _reset(session: Session, state: EvidenceState) -> None:
    session.execute(text("TRUNCATE packet_fact, reception_fact, link_fact, telemetry_fact"))
    state.version, state.ready = EVIDENCE_VERSION, False
    state.stage, state.cursor = FIRST_STAGE, START
    session.flush()


def _fixture_stage(
    model: type[ReplayPacket] | type[ReplayReception] | type[ReplayLink], section: str
) -> Stage:
    def process(session: Session, cursor: str, size: int) -> str | None:
        rows = session.execute(
            select(model.id, model.payload).where(model.id > cursor).order_by(model.id).limit(size)
        ).all()
        if not rows:
            return None
        batch = decode_replay({section: [payload for _id, payload in rows]})
        install_fixture_evidence(session, batch)
        return rows[-1].id

    return process


def _packet_stage(session: Session, cursor: str, size: int) -> str | None:
    ids = session.scalars(
        select(LogicalPacketRow.id)
        .where(LogicalPacketRow.id > cursor)
        .order_by(LogicalPacketRow.id)
        .limit(size)
    ).all()
    if not ids:
        return None
    # One range reads each daily index once. A list of IDs would search all of them per ID.
    copies = session.scalars(
        history_copies(
            ObservationHistoryRow.logical_id > cursor, ObservationHistoryRow.logical_id <= ids[-1]
        )
    )
    # Rebuilding a read projection is not a late observation. Open summaries still
    # need a new computation, while final summaries retain their recorded completeness.
    sync_packet_evidence(session, ids, rows=copies, record_final_changes=False)
    return ids[-1]


# Stage names are stored, so a renamed stage cannot continue an earlier rebuild.
STAGES: dict[str, Stage] = {
    "fixture_packets": _fixture_stage(ReplayPacket, "packets"),
    "fixture_receptions": _fixture_stage(ReplayReception, "receptions"),
    "fixture_links": _fixture_stage(ReplayLink, "links"),
    "packets": _packet_stage,
}
FIRST_STAGE = next(iter(STAGES))
