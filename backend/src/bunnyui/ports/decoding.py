"""What the decoding service needs from storage."""

from datetime import datetime
from typing import Protocol

from bunnyui.domain.decoding import DecodingJob, DecodingJobs


class DecodingRepository(Protocol):
    def jobs(self) -> DecodingJobs: ...

    def start(
        self, channel_id: str, since: datetime, until: datetime, actor: str, request_key: str
    ) -> DecodingJob:
        """Start one job. An exact retry returns the first one."""
        ...

    def stop(self, job_id: str, actor: str) -> DecodingJob: ...

    def resume(self, job_id: str, actor: str) -> DecodingJob: ...
