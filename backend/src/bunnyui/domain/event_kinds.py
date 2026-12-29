"""Public event names, kept apart from the durable work kinds that produce the events.

Committed work keeps its original `mqtt.*` kinds for every protocol, because pending rows,
idempotency keys, and quarantine records depend on them. Events stored by an earlier
release can also have those names. Clients only see the protocol-neutral names.
"""

from typing import Literal

PublicEventKind = Literal[
    "fixture.loaded",
    "node.watched",
    "source.observation",
    "source.changed",
    "source.health",
    "source.gap",
    "node.enrolled",
    "source.check.finished",
    "source.check.expired",
    "node.position.overridden",
    "projection.health",
    "storage.health",
    "storage.policy.changed",
    "rules.changed",
    "messages.changed",
]

_RENAMED: dict[str, PublicEventKind] = {
    "mqtt.observation": "source.observation",
    "mqtt.source.changed": "source.changed",
    "mqtt.source.health": "source.health",
    "mqtt.source.gap": "source.gap",
    "mqtt.node.enrolled": "node.enrolled",
    "mqtt.source.check.finished": "source.check.finished",
    "mqtt.source.check.expired": "source.check.expired",
}


def public_event_kind(kind: str) -> str:
    """Return the public name of an event. A name that never changed stays as it is."""
    return _RENAMED.get(kind, kind)
