"""Queue metadata changes in their caller's transaction for the single projector."""

from datetime import datetime
from typing import Any
from uuid import uuid4

from bunnyui.domain.observations import utc_now
from bunnyui.storage.models import CommittedWork
from sqlalchemy.orm import Session


def queue_work(
    session: Session,
    kind: str,
    payload: dict[str, Any],
    request_key: str,
    *,
    created_at: datetime | None = None,
) -> str:
    id = uuid4()
    session.add(
        CommittedWork(
            id=id,
            idempotency_key=request_key,
            kind=kind,
            payload=payload,
            created_at=created_at if created_at is not None else utc_now(),
        )
    )
    return str(id)
