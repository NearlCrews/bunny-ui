"""The facts that a rule can see: what happened, and the state of the world at that time.

Storage gathers these values and copies them into run history, so a run never depends on
a history row that can expire. No value here holds a message body except `Reception`,
which exists only while one event is evaluated.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum

from bunnyui.domain.command_routing import Operation

# A live event that waited longer than this describes the past. Acting on it would replay it.
MAX_EVENT_AGE = timedelta(minutes=2)
# Other sources can hear the same message within this time, before a responder is chosen.
RESPONDER_WINDOW = timedelta(seconds=3)
# Longer than the propagation and replay windows of one packet together.
EVENT_KEY_LIFETIME = timedelta(hours=25)
MAX_RECEPTIONS = 16
# Evaluation normally deletes message text within seconds.
MESSAGE_LIFETIME = timedelta(minutes=10)


class InputRefusal(StrEnum):
    """Why a stored record is not input for any rule."""

    RETAINED = "retained_input"
    CACHED = "cached_input"
    DELAYED = "delayed_input"
    IMPORTED = "imported_input"
    NOT_LIVE = "input_not_live"
    REPLAY = "replay_suppressed"
    NOT_TRAFFIC = "not_traffic"
    OWN_MESSAGE = "own_message"
    TAPBACK = "tapback_input"
    DIRECT_MESSAGE = "direct_message_input"


_CLASS_REFUSALS = {
    "retained": InputRefusal.RETAINED,
    "device_cache": InputRefusal.CACHED,
    "delayed": InputRefusal.DELAYED,
    "import": InputRefusal.IMPORTED,
}


def input_refusal(
    ingest_class: str, *, possible_replay: bool, counts_as_traffic: bool
) -> InputRefusal | None:
    """Admit only a live record of new traffic. An unknown class is refused."""
    if ingest_class != "live":
        return _CLASS_REFUSALS.get(ingest_class, InputRefusal.NOT_LIVE)
    if possible_replay:
        return InputRefusal.REPLAY
    return None if counts_as_traffic else InputRefusal.NOT_TRAFFIC


@dataclass(frozen=True)
class Reception:
    """How one connected radio received a message, on its own channel number.

    An MQTT observation source reports no channel number and cannot answer, so it is never
    a reception here. A radio can still receive a message through its own MQTT client.
    """

    source_id: str
    channel_index: int
    via_mqtt: bool
    snr_db: float | None = None
    rssi_dbm: float | None = None
    hops_away: int | None = None
    # None when no enabled rule needed the text, or when it is no longer available.
    text: str | None = field(default=None, repr=False)


@dataclass(frozen=True)
class MessageFacts:
    packet_id: int
    receptions: tuple[Reception, ...]

    @property
    def text(self) -> str | None:
        """Return what the listed receptions carried.

        A forged packet can repeat a sender and packet ID with other text on another channel,
        so each reception keeps its own.
        """
        return next((item.text for item in self.receptions if item.text is not None), None)


@dataclass(frozen=True)
class RuleEvent:
    """One logical event. `key` is stable, so storage can evaluate the event once."""

    kind: str
    key: str
    network_id: str
    occurred_at: datetime
    node_id: str | None = None
    source_id: str | None = None
    message: MessageFacts | None = None
    # No source received the cause over RF, so the evidence came from a broker alone.
    mqtt_only: bool = False
    # The cause is itself the result of a rule.
    automated: bool = False
    # Small public values for run history, such as a metric or a command ID.
    details: Mapping[str, str | int | float | bool] = field(
        default_factory=lambda: dict[str, str | int | float | bool]()
    )


@dataclass(frozen=True)
class Measurement:
    value: float
    received_at: datetime | None


@dataclass(frozen=True)
class NodeFacts:
    id: str
    name: str
    native_id: str
    network_id: str
    protocol: str = "meshtastic"
    watched: bool = False
    # One of the radios that this installation is connected to.
    own: bool = False
    # An unresolved key conflict. The node is not a target until someone reviews it.
    conflicted: bool = False
    mqtt_only: bool = False
    last_heard_at: datetime | None = None
    metrics: Mapping[str, Measurement] = field(default_factory=lambda: dict[str, Measurement]())


@dataclass(frozen=True)
class SourceFacts:
    """One physical radio that could transmit, as its last verified report describes it."""

    id: str
    name: str
    network_id: str
    physical_id: str
    # Why the radio cannot send at all, or None.
    reason: str | None = None
    hop_limit: int | None = None
    channels: tuple[int, ...] = ()
    # The same facts for a target that only MQTT reaches.
    mqtt_reason: str | None = "no_command_radio_selected"
    mqtt_channels: tuple[int, ...] = ()
    modem_preset: str | None = None
    # None when the radio has not reported recently.
    channel_utilization: float | None = None
    held_until: datetime | None = None
    waiting_automated: int = 0


@dataclass(frozen=True)
class Transmission:
    """One automated send that counts toward intervals and airtime budgets."""

    operation: Operation
    physical_id: str
    network_id: str
    target_id: str
    at: datetime
    airtime_ms: int


@dataclass(frozen=True)
class Budgets:
    """Estimated automated airtime in any rolling hour."""

    source_ms: int
    network_ms: int


@dataclass(frozen=True)
class World:
    now: datetime
    budgets: Budgets
    sources: tuple[SourceFacts, ...] = ()
    nodes: Mapping[str, NodeFacts] = field(default_factory=lambda: dict[str, NodeFacts]())
    # A bounded list of target nodes for each request action, by its position in the rule.
    # The node that waited longest since its last request comes first.
    candidates: Mapping[int, tuple[str, ...]] = field(
        default_factory=lambda: dict[int, tuple[str, ...]]()
    )
    recent: tuple[Transmission, ...] = ()
    # When each cooldown key of the rule ends.
    cooldowns: Mapping[str, datetime] = field(default_factory=lambda: dict[str, datetime]())
    automation_paused: bool = False
    transmissions_paused: bool = False
    fixture_mode: bool = False
    acted_at: tuple[datetime, ...] = ()
