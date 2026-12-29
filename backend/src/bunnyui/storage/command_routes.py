"""Command readiness comes from configured ownership and verified radio metadata."""

from collections.abc import Collection
from datetime import timedelta

from bunnyui.domain.command_routing import (
    BROADCAST_ID,
    CommandError,
    CommandRadio,
    CommandTarget,
)
from bunnyui.domain.command_views import (
    CommandSourceOption,
    NodeCommandCapabilities,
    PreparedCommandRoute,
)
from bunnyui.domain.observations import NodeNotFound, Protocol, utc_now
from bunnyui.storage.database import Database
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.models import RuntimeState
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.orm import Session


def _node(session: Session, node_id: str) -> NodeIdentityRow:
    node = session.get(NodeIdentityRow, node_id)
    if node is None:
        raise NodeNotFound
    return node


def mqtt_only_nodes(session: Session, node_ids: Collection[str]) -> frozenset[str]:
    """Report positive evidence that only MQTT hears a node, never missing evidence.

    A radio received a live or delayed packet itself, so either one rules this out. A cached
    record proves no reception, but its MQTT flag still names the path. Without any evidence
    the reachability is unknown, and an ordinary attempt through the radio stays possible.
    """
    if not node_ids:
        return frozenset()
    node, history = NodeIdentityRow, ObservationHistoryRow
    payload = history.payload
    # Records from before direct sources existed name no connection. All came from MQTT.
    connection = func.coalesce(payload["connection"].astext, "mqtt")
    via_mqtt = payload["via_mqtt"].astext == "true"

    def observed(*facts: ColumnElement[bool]) -> ColumnElement[bool]:
        """Check for one retained record of the node, starting from its sender index."""
        return (
            select(history.receipt_id)
            .where(
                history.network_id == node.network_id,
                history.native_sender == node.native_id,
                history.protocol == "meshtastic",
                *facts,
            )
            .correlate(node)
            .exists()
        )

    by_radio = observed(
        connection.in_(("serial", "bluetooth", "tcp")),
        ~via_mqtt,
        payload["ingest_class"].astext.in_(("live", "delayed")),
    )
    return frozenset(
        session.scalars(
            select(node.id).where(
                node.id.in_(sorted(node_ids)),
                node.protocol == "meshtastic",
                ~by_radio,
                observed(or_(connection == "mqtt", via_mqtt)),
            )
        )
    )


def radio_profile(
    session: Session, source: SourceConfigurationRow, *, mqtt_only: bool = False
) -> CommandSourceOption:
    health = session.get(SourceHealthRow, source.id)
    generation = session.get(SourceGenerationRow, (source.id, source.generation))
    payload = health.payload if health is not None else {}
    physical = str(source.settings.get("expected_node_id", "")).lower()
    hop = payload.get("radio_hop_limit")
    if type(hop) is not int or not 0 <= hop <= 7:
        hop = None
    channels = tuple(
        sorted(
            {
                value
                for value in payload.get("radio_channel_indices", ())
                if type(value) is int and 0 <= value <= 7
            }
        )
    )
    reason = None
    if not source.settings.get("enabled"):
        reason = "source_disabled"
    elif (
        health is None
        or generation is None
        or generation.revision != source.revision
        or generation.network_id != source.network_id
        or health.generation != source.generation
        or not timedelta(0) <= utc_now() - health.occurred_at <= timedelta(seconds=90)
        or payload.get("state") not in {"connected", "limited"}
        or payload.get("radio_node_id") != physical
        or payload.get("probe_active")
    ):
        reason = "no_verified_radio_session"
    elif payload.get("radio_tx_enabled") is not True:
        reason = "radio_transmit_disabled_or_unknown"
    elif hop is None:
        reason = "configured_hop_limit_unknown"
    elif not channels:
        reason = "radio_channels_unknown"
    if mqtt_only and reason is None:
        if source.settings.get("mqtt_command_radio") is not True:
            reason = "no_command_radio_selected"
        else:
            mqtt_channels = payload.get("mqtt_command_channels", ())
            channels = tuple(channel for channel in channels if channel in mqtt_channels)
            if not channels:
                reason = payload.get("mqtt_command_reason") or "mqtt_command_path_unverified"
    names: dict[str, str] = payload.get("radio_channel_names") or {}
    return CommandSourceOption(
        source.id,
        source.settings["name"],
        physical,
        reason is None,
        reason,
        hop,
        channels,
        {key: names[key] for key in map(str, channels) if key in names},
    )


def _ready_radio(
    session: Session, source_id: str, network_id: str, channel_index: int, *, mqtt_only: bool
) -> CommandRadio:
    source = session.get(SourceConfigurationRow, source_id)
    if source is None or source.kind != "direct":
        raise CommandError("source_not_command_radio", 409)
    if source.network_id != network_id:
        raise CommandError("different_network", 409)
    profile = radio_profile(session, source, mqtt_only=mqtt_only)
    if not profile.ready:
        raise CommandError(profile.reason or "no_verified_radio_session", 409)
    if channel_index not in profile.channel_indices:
        raise CommandError("radio_channel_disabled", 409)
    return CommandRadio(
        source.id,
        source.network_id,
        Protocol.MESHTASTIC,
        profile.physical_id,
        source.generation,
        profile.hop_limit,
        selected_for_mqtt=mqtt_only,
    )


def prepare_node_route(
    session: Session, node_id: str, source_id: str, channel_index: int
) -> tuple[CommandRadio, CommandTarget]:
    """Check one node, radio, and channel for a request to that node."""
    node = _node(session, node_id)
    if node.protocol != "meshtastic":
        raise CommandError("meshcore_operation_unproven", 409)
    mqtt = node.id in mqtt_only_nodes(session, (node.id,))
    radio = _ready_radio(session, source_id, node.network_id, channel_index, mqtt_only=mqtt)
    assert node.native_id is not None
    target = CommandTarget(node.network_id, Protocol.MESHTASTIC, f"!{node.native_id:08x}", mqtt)
    return radio, target


def prepare_channel_route(
    session: Session, network_id: str, source_id: str, channel_index: int
) -> tuple[CommandRadio, CommandTarget]:
    """Check one radio and channel for a message to every node on that channel."""
    radio = _ready_radio(session, source_id, network_id, channel_index, mqtt_only=False)
    return radio, CommandTarget(
        network_id, Protocol.MESHTASTIC, BROADCAST_ID, mqtt_only=False, broadcast=True
    )


class PostgresCommandRoutes:
    def __init__(self, database: Database) -> None:
        self._database = database

    def capabilities(self, node_id: str) -> NodeCommandCapabilities:
        with self._database.session("REPEATABLE READ") as session:
            node = _node(session, node_id)
            state = session.get(RuntimeState, 1)
            if state is None:
                raise CommandError("runtime_state_unavailable", 503)
            rows = (
                list(
                    session.scalars(
                        select(SourceConfigurationRow)
                        .where(
                            SourceConfigurationRow.network_id == node.network_id,
                            SourceConfigurationRow.kind == "direct",
                        )
                        .order_by(SourceConfigurationRow.id)
                        .limit(65)
                    )
                )
                if node.protocol == "meshtastic"
                else []
            )
            mqtt = node.id in mqtt_only_nodes(session, (node.id,))
            reason = "meshcore_operation_unproven" if node.protocol != "meshtastic" else None
            options = tuple(radio_profile(session, row, mqtt_only=mqtt) for row in rows[:64])
            if mqtt and reason is None and not any(option.ready for option in options):
                selected = [
                    option
                    for option, row in zip(options, rows[:64], strict=True)
                    if row.settings.get("mqtt_command_radio") is True
                ]
                reason = selected[0].reason if selected else "no_command_radio_selected"
            if reason is None and not options:
                reason = "no_connected_radio"
            native = (
                f"!{node.native_id:08x}"
                if node.native_id is not None
                else "meshcore:" + str(node.native_key)
            )
            return NodeCommandCapabilities(
                node.id,
                native,
                node.network_id,
                node.protocol,
                mqtt,
                node.identity_state == "conflicted",
                reason,
                options,
                len(rows) > 64,
                str(state.epoch),
            )

    def prepare(self, node_id: str, source_id: str, channel_index: int) -> PreparedCommandRoute:
        with self._database.session("REPEATABLE READ") as session:
            state = session.get(RuntimeState, 1)
            if state is None:
                raise CommandError("runtime_state_unavailable", 503)
            radio, target = prepare_node_route(session, node_id, source_id, channel_index)
            return PreparedCommandRoute(radio, target, str(state.epoch))
