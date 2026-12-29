"""One liveness-aware source state for every cursor-consistent read model."""

from datetime import datetime

from bunnyui.domain.sources import effective_source_state
from bunnyui.storage.models import SourceProjection
from bunnyui.storage.source_tables import SourceConfigurationRow, SourceHealthRow

DELETED = "deleted"
# A deleted source stays only as the name of what it recorded.
LISTED = SourceProjection.state != DELETED


def projected_source_state(
    projection: SourceProjection,
    config: SourceConfigurationRow | None,
    health: SourceHealthRow | None,
    now: datetime,
) -> str:
    """Pass rows from one transaction and one clock reading, so that APIs agree.

    A dead collector writes no final health record, so its last projected state
    cannot be trusted alone. Sources without configuration, such as fixtures, have
    no collector heartbeat and keep their projected state.
    """
    if config is None:
        return projection.state
    observed = health.payload.get("state", projection.state) if health else projection.state
    return effective_source_state(
        enabled=config.settings.get("enabled", False),
        generation=config.generation,
        observed_generation=health.generation if health else None,
        state=observed if isinstance(observed, str) else "unknown",
        observed_at=health.occurred_at if health else None,
        now=now,
    )
