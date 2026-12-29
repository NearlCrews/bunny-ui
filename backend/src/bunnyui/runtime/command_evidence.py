"""Which received frames are evidence for a command that this session already dispatched.

Ordinary evidence needs a packet that the session classified as a fresh reception. A local
probe suspends that classification for every packet, so a reply that overlaps a probe is
checked here against its own request instead. The packet's observation stays conservative.
"""

from collections.abc import Mapping
from datetime import datetime

from bunnyui.domain.command_routing import CommandRadio
from bunnyui.domain.commands import Command, CommandEvidence
from bunnyui.domain.ingestion import MeshObservation
from bunnyui_meshtastic.command_wire import command_evidence, correlated_packet
from bunnyui_meshtastic.session import RadioSession


def received_evidence(
    raw: bytes,
    observations: tuple[MeshObservation, ...],
    at: datetime,
    *,
    radio: CommandRadio,
    session: RadioSession,
    active: Mapping[int, Command],
) -> CommandEvidence | None:
    """Return evidence only for a packet that names one of the active requests."""
    packet = correlated_packet(raw)
    command = active.get(packet.decoded.request_id) if packet is not None else None
    if packet is None or command is None:
        return None

    def evidence(samples: tuple[MeshObservation, ...]) -> CommandEvidence | None:
        return command_evidence(
            raw,
            samples,
            source_id=radio.source_id,
            generation=radio.generation,
            network_id=radio.network_id,
            physical_id=radio.physical_id,
            received_at=at,
            session_verified=session.ready,
        )

    # This includes a routing report of the radio itself, which has no reception metrics.
    found = evidence(observations)
    if found is not None:
        return found
    request, sent = command.request, command.dispatch
    if (
        sent is None
        or sent.generation != radio.generation
        or (request.radio.source_id, request.radio.physical_id)
        != (radio.source_id, radio.physical_id)
        or f"!{getattr(packet, 'from'):08x}" != request.target.native_id
        or f"!{packet.to:08x}" != radio.physical_id
        or not sent.at <= at < sent.at + request.response_timeout
    ):
        return None
    reply = session.reply_during_probe(packet, at, sent_at=sent.at)
    return evidence((reply,)) if reply is not None else None
