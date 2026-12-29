"""A job that decodes stored packets with a channel key that was added later."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

# Stored packets expire after this time, so an earlier start would find nothing.
MAX_DECODING_RANGE = timedelta(days=90)
MAX_LISTED_JOBS = 50


class DecodingState(StrEnum):
    RUNNING = "running"
    # A person stopped it, and can continue it from the same packet.
    STOPPED = "stopped"
    FINISHED = "finished"
    FAILED = "failed"


@dataclass(frozen=True)
class DecodingJob:
    id: str
    network_id: str
    channel_id: str
    channel_name: str
    key_revision: int
    since: datetime
    until: datetime
    state: DecodingState
    # Why it failed.
    code: str | None
    # Every packet before this time has been examined.
    reached: datetime
    # Packets without a matching key that the job examined, and those that it decoded first.
    examined: int
    decoded: int
    # Decoded text packets of a conversation, with or without stored text.
    messages: int
    created_at: datetime
    ended_at: datetime | None


@dataclass(frozen=True)
class DecodingJobs:
    jobs: tuple[DecodingJob, ...]
