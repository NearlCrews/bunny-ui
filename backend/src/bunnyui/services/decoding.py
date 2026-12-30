"""Authorized decoding of stored packets with a channel key that was added later."""

from collections.abc import Callable
from datetime import UTC, datetime

from bunnyui.domain.auth import Principal, require_permissions
from bunnyui.domain.decoding import MAX_DECODING_RANGE, DecodingJob, DecodingJobs
from bunnyui.domain.messages import MessageError
from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import identifier
from bunnyui.ports.decoding import DecodingRepository
from bunnyui.services.auth import actor_id

# A job can store text, and its counts show that messages exist.
PERMISSIONS = ("admin", "messages:read")


class DecodingService:
    def __init__(
        self, repository: DecodingRepository, clock: Callable[[], datetime] = utc_now
    ) -> None:
        self._repository, self._clock = repository, clock

    def jobs(self, principal: Principal) -> DecodingJobs:
        require_permissions(principal, *PERMISSIONS)
        return self._repository.jobs()

    def start(
        self,
        principal: Principal,
        channel_id: str,
        since: datetime,
        until: datetime,
        request_key: str,
    ) -> DecodingJob:
        require_permissions(principal, *PERMISSIONS)
        identifier(channel_id)
        try:
            since, until = since.astimezone(UTC), until.astimezone(UTC)
        except OverflowError, ValueError:
            raise MessageError("invalid_decoding_range") from None
        if until <= since or until - since > MAX_DECODING_RANGE or since >= self._clock():
            raise MessageError("invalid_decoding_range")
        return self._repository.start(channel_id, since, until, actor_id(principal), request_key)

    def stop(self, principal: Principal, job_id: str) -> DecodingJob:
        require_permissions(principal, *PERMISSIONS)
        identifier(job_id)
        return self._repository.stop(job_id, actor_id(principal))

    def resume(self, principal: Principal, job_id: str) -> DecodingJob:
        require_permissions(principal, *PERMISSIONS)
        identifier(job_id)
        return self._repository.resume(job_id, actor_id(principal))
