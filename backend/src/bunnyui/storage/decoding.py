"""Decode stored packets with a channel key that was added later, one small batch at a time.

A job reads history and never changes it. It queues no observation, so no rule, count, or
map can react to it, and nothing is sent.

Lock order: the job, then the projector, the policy, the conversation, and the messages.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid7

from bunnyui.domain.decoding import MAX_LISTED_JOBS, DecodingJob, DecodingJobs, DecodingState
from bunnyui.domain.ingestion import MeshObservation
from bunnyui.domain.messages import MessageError
from bunnyui.domain.observation_codec import decode_observation
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.runtime_sources import RuntimeChannel
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.message_ingestion import (
    announce_messages,
    hold_projector,
    record_decoded,
    take_change,
)
from bunnyui.storage.message_tables import DecodedPacketRow, DecodingJobRow
from bunnyui.storage.messages import change_once, record_change
from bunnyui.storage.source_runtime import CHANNEL_SECRET, runtime_channel
from bunnyui.storage.source_tables import ChannelRow
from sqlalchemy import and_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

# Packets that one batch passes over, and those that it tries to decode.
PAGE = 1000
MAX_ATTEMPTS = 100

Decode = Callable[[MeshObservation], MeshObservation | None]


class DecodingUnavailable(Exception):
    """This process cannot open the key. The code is stable and public."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


class PostgresDecodingRepository:
    def __init__(self, database: Database, clock: Callable[[], datetime] = utc_now) -> None:
        self._database, self._clock = database, clock

    def jobs(self) -> DecodingJobs:
        with self._database.session("REPEATABLE READ") as session:
            rows = session.scalars(
                select(DecodingJobRow)
                .order_by(DecodingJobRow.created_at.desc(), DecodingJobRow.id.desc())
                .limit(MAX_LISTED_JOBS)
            )
            return DecodingJobs(tuple(_view(row) for row in rows))

    def start(
        self, channel_id: str, since: datetime, until: datetime, actor: str, request_key: str
    ) -> DecodingJob:
        id = str(uuid7())

        def change(session: Session, now: datetime) -> str:
            channel = _idle_channel(session, channel_id)
            session.add(
                DecodingJobRow(
                    id=id,
                    network_id=channel.network_id,
                    channel_id=channel.id,
                    channel_name=channel.name,
                    key_revision=channel.revision,
                    since=since,
                    until=until,
                    state=DecodingState.RUNNING.value,
                    reached=since,
                    reached_receipt="",
                    examined=0,
                    decoded=0,
                    messages=0,
                    created_at=now,
                    updated_at=now,
                )
            )
            return "started"

        request = [channel_id, since.isoformat(), until.isoformat()]
        started = change_once(
            self._database, self._clock, "decoding.start", id, actor, request_key, request, change
        )
        with self._database.session() as session:
            row = session.get(DecodingJobRow, started)
            if row is None:
                raise MessageError("decoding_job_not_found", 404)
            return _view(row)

    def stop(self, job_id: str, actor: str) -> DecodingJob:
        """Stop a running job. One that already ended stays as it is."""
        with self._database.session() as session:
            row = _locked_job(session, job_id)
            if row.state == DecodingState.RUNNING:
                now = self._clock()
                _end(row, DecodingState.STOPPED, now)
                record_change(session, "decoding.stop", job_id, actor, "stopped", now)
            return _view(row)

    def resume(self, job_id: str, actor: str) -> DecodingJob:
        """Continue a stopped or failed job after the last packet that it examined."""
        with self._database.session() as session:
            row = _locked_job(session, job_id)
            if row.state == DecodingState.FINISHED:
                raise MessageError("decoding_job_finished", 409)
            if row.state != DecodingState.RUNNING:
                channel = _idle_channel(session, row.channel_id)
                if channel.revision != row.key_revision:
                    raise MessageError("channel_key_changed", 409)
                now = self._clock()
                row.state, row.code = DecodingState.RUNNING.value, None
                row.ended_at, row.updated_at = None, now
                record_change(session, "decoding.continue", job_id, actor, "started", now)
            return _view(row)


@dataclass(frozen=True)
class _Page:
    """Where a batch ends, and the packets in it that could be decoded."""

    reached: tuple[datetime, str]
    packets: tuple[ObservationHistoryRow, ...]
    last: bool


def decode_batch(
    database: Database, open_key: Callable[[RuntimeChannel], Decode], now: datetime
) -> bool:
    """Advance the job that waited longest. Return whether there was one."""
    with database.session() as session:
        job = session.scalar(
            select(DecodingJobRow)
            .where(DecodingJobRow.state == DecodingState.RUNNING.value)
            .order_by(DecodingJobRow.updated_at, DecodingJobRow.id)
            .limit(1)
            .with_for_update(skip_locked=True)
        )
        if job is None:
            return False
        job.updated_at = now
        channel = session.get(ChannelRow, job.channel_id, options=[CHANNEL_SECRET])
        if channel is None or channel.revision != job.key_revision:
            _end(job, DecodingState.FAILED, now, "channel_key_changed")
        else:
            try:
                decode = open_key(runtime_channel(channel))
            except DecodingUnavailable as error:
                _end(job, DecodingState.FAILED, now, error.code)
            else:
                _advance(session, job, decode, now)
        if take_change(session) or job.state != DecodingState.RUNNING:
            announce_messages(session)
        return True


def _advance(session: Session, job: DecodingJobRow, decode: Decode, now: datetime) -> None:
    page = _page(session, job)
    provenance = {
        "job_id": job.id,
        "channel_id": job.channel_id,
        "key_revision": job.key_revision,
        "at": now.isoformat(),
    }
    if page.packets:
        hold_projector(session)
    for row in page.packets:
        job.examined += 1
        found = decode(decode_observation(row.payload))
        if found is None:
            continue
        job.decoded += _remember(session, job, row, found.packet_type, now)
        job.messages += record_decoded(session, row, found, provenance, now)
    job.reached, job.reached_receipt = page.reached
    if page.last:
        _end(job, DecodingState.FINISHED, now)


def _page(session: Session, job: DecodingJobRow) -> _Page:
    """Read the next packets in the order of the primary key, whatever their state.

    The number of rows is therefore bounded, even where almost nothing is encrypted.
    """
    history = ObservationHistoryRow
    opaque = and_(
        history.network_id == job.network_id,
        history.protocol == Protocol.MESHTASTIC.value,
        history.payload["decode_state"].astext == "encrypted_no_matching_key",
        history.payload["ciphertext"].astext.is_not(None),
    )
    passed = list(
        session.execute(
            select(history.received_at, history.receipt_id, opaque)
            .where(
                # The first condition lets PostgreSQL skip whole partitions.
                history.received_at >= job.reached,
                history.received_at < job.until,
                tuple_(history.received_at, history.receipt_id)
                > tuple_(job.reached, job.reached_receipt),
            )
            .order_by(history.received_at, history.receipt_id)
            .limit(PAGE)
        )
    )
    chosen = [index for index, row in enumerate(passed) if row[2]]
    last = len(passed) < PAGE
    if len(chosen) > MAX_ATTEMPTS:
        chosen, last = chosen[:MAX_ATTEMPTS], False
        passed = passed[: chosen[-1] + 1]
    if not passed:
        return _Page((job.reached, job.reached_receipt), (), last)
    found = [(passed[index][0], passed[index][1]) for index in chosen]
    packets = (
        session.scalars(
            select(history)
            .where(
                history.received_at >= found[0][0],
                history.received_at <= found[-1][0],
                history.receipt_id.in_([id for _, id in found]),
            )
            .order_by(history.received_at, history.receipt_id)
        ).all()
        if found
        else ()
    )
    return _Page((passed[-1][0], passed[-1][1]), tuple(packets), last)


def _remember(
    session: Session,
    job: DecodingJobRow,
    row: ObservationHistoryRow,
    packet_type: str,
    now: datetime,
) -> bool:
    """Record the first decoding of a packet, and return whether this was it."""
    first = session.scalar(
        insert(DecodedPacketRow)
        .values(
            receipt_id=row.receipt_id,
            received_at=row.received_at,
            job_id=job.id,
            channel_id=job.channel_id,
            key_revision=job.key_revision,
            packet_type=packet_type,
            at=now,
        )
        .on_conflict_do_nothing()
        .returning(DecodedPacketRow.receipt_id)
    )
    return first is not None


def _idle_channel(session: Session, channel_id: str) -> ChannelRow:
    """Return a channel under a lock, unless a job already runs with its key."""
    channel = session.get(ChannelRow, channel_id, with_for_update=True)
    if channel is None:
        raise MessageError("channel_key_not_found", 404)
    running = session.scalar(
        select(DecodingJobRow.id).where(
            DecodingJobRow.channel_id == channel_id,
            DecodingJobRow.state == DecodingState.RUNNING.value,
        )
    )
    if running is not None:
        raise MessageError("decoding_already_running", 409)
    return channel


def _locked_job(session: Session, job_id: str) -> DecodingJobRow:
    row = session.get(DecodingJobRow, job_id, with_for_update=True)
    if row is None:
        raise MessageError("decoding_job_not_found", 404)
    return row


def _end(row: DecodingJobRow, state: DecodingState, now: datetime, code: str | None = None) -> None:
    row.state, row.code, row.ended_at = state.value, code, now


def _view(row: DecodingJobRow) -> DecodingJob:
    return DecodingJob(
        row.id,
        row.network_id,
        row.channel_id,
        row.channel_name,
        row.key_revision,
        row.since,
        row.until,
        DecodingState(row.state),
        row.code,
        row.reached,
        row.examined,
        row.decoded,
        row.messages,
        row.created_at,
        row.ended_at,
    )
