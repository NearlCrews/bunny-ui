"""Translate stored radio commands and receptions into honest message delivery views."""

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from bunnyui.domain.command_routing import PERSONAL_TEXTS, Operation
from bunnyui.domain.commands import WAITING_STATES, CommandState, EvidenceKind
from bunnyui.domain.message_views import (
    CancelAuthority,
    DeliveryEvidence,
    DeliveryEvidenceKind,
    DeliveryState,
    MessageDelivery,
    delivery_state,
)
from bunnyui.domain.sources import mesh_node_id, node_number
from bunnyui.storage.command_tables import CommandRow

_EVIDENCE_KINDS = frozenset(
    {
        EvidenceKind.BROKER_ACK.value,
        EvidenceKind.BROKER_COPY.value,
        EvidenceKind.TRANSMIT_REPORT.value,
        EvidenceKind.ROUTING_ACK.value,
        EvidenceKind.ROUTING_ERROR.value,
    }
)
_MAX_EVIDENCE = 64


def _gateway_node_id(network_id: str, gateway_id: str | None) -> str | None:
    if gateway_id is None:
        return None
    try:
        return mesh_node_id(network_id, node_number(gateway_id))
    except ValueError:
        return None


def evidence_source_ids(commands: Iterable[CommandRow]) -> set[str]:
    return {
        str(item["source_id"])
        for row in commands
        for item in (row.evidence or ())
        if item.get("kind") in _EVIDENCE_KINDS and item.get("source_id")
    }


def evidence_gateway_nodes(commands: Iterable[CommandRow]) -> set[str]:
    nodes: set[str] = set()
    for row in commands:
        for item in row.evidence or ():
            if item.get("kind") not in _EVIDENCE_KINDS:
                continue
            gateway = _gateway_node_id(row.network_id, item.get("gateway_id"))
            if gateway is not None:
                nodes.add(gateway)
    return nodes


def has_transmission_proof(
    command: CommandRow, receptions: Sequence[dict[str, Any]], *, conflicting: bool
) -> bool:
    """Report whether accepted evidence proves the radio transmitted this packet over RF.

    A reception counts only when it is not via MQTT, is live or delayed, and the message is
    not conflicting. Another source's reception counts directly; the sending radio's own
    reception counts only with at least one hop, because its own echo proves nothing.
    """
    state = CommandState(command.state)
    if state in {CommandState.TRANSMITTED, CommandState.GATEWAY_HANDLED, CommandState.COMPLETED}:
        return True
    for item in command.evidence or ():
        kind = item.get("kind")
        if kind == EvidenceKind.TRANSMIT_REPORT.value:
            return True
        if (
            kind == EvidenceKind.BROKER_COPY.value
            and item.get("gateway_id") != command.physical_id
            and not bool(item.get("via_mqtt", False))
        ):
            return True
    if conflicting:
        return False
    for reception in receptions:
        if reception.get("via_mqtt") or reception.get("ingest_class") not in {"live", "delayed"}:
            continue
        if reception.get("source_id") != command.source_id:
            return True
        hops = reception.get("hops_away")
        if type(hops) is int and hops >= 1:
            return True
    return False


def delivery_view(
    row: CommandRow | None,
    receptions: Sequence[dict[str, Any]],
    *,
    conflicting: bool,
    authority: CancelAuthority | None,
    sources: Mapping[str, str],
    gateways: Mapping[str, str],
) -> MessageDelivery | None:
    if row is None:
        return None
    operation = Operation(row.operation)
    cmd_state = CommandState(row.state)
    transmitted = has_transmission_proof(row, receptions, conflicting=conflicting)
    state = delivery_state(cmd_state, operation, transmitted=transmitted)
    queued_at = datetime.fromisoformat(str(row.request["created_at"])).astimezone(UTC)
    earliest_send_at = (
        row.earliest_send_at.astimezone(UTC)
        if state is DeliveryState.WAITING and row.earliest_send_at is not None
        else None
    )
    dispatched_at = row.dispatched_at.astimezone(UTC) if row.dispatched_at is not None else None
    timeout = int(row.request["response_timeout_seconds"])
    response_deadline = (
        dispatched_at + timedelta(seconds=timeout) if dispatched_at is not None else None
    )
    can_cancel = (
        cmd_state in WAITING_STATES
        and authority is not None
        and (
            authority.can_cancel_any
            or (
                authority.can_cancel_own
                and row.actor_id == authority.actor
                and operation in PERSONAL_TEXTS
            )
        )
    )
    evidence: list[DeliveryEvidence] = []
    for item in (row.evidence or ())[:_MAX_EVIDENCE]:
        kind = item.get("kind")
        if kind not in _EVIDENCE_KINDS:
            continue
        source_id = str(item["source_id"])
        gateway_id = item.get("gateway_id")
        gateway_node = _gateway_node_id(row.network_id, gateway_id)
        evidence.append(
            DeliveryEvidence(
                kind=cast(DeliveryEvidenceKind, kind),
                at=datetime.fromisoformat(str(item["observed_at"])).astimezone(UTC),
                source_id=source_id,
                source_name=sources.get(source_id),
                gateway_id=str(gateway_id) if gateway_id is not None else None,
                gateway_name=gateways.get(gateway_node) if gateway_node is not None else None,
                via_mqtt=bool(item.get("via_mqtt", False)),
                self_origin=item.get("origin_id") == row.physical_id,
                error_code=str(item["error_code"]) if item.get("error_code") is not None else None,
            )
        )
    return MessageDelivery(
        command_id=row.id,
        state=state,
        reason=row.reason,
        changed_at=row.changed_at.astimezone(UTC),
        source_id=row.source_id,
        queued_at=queued_at,
        earliest_send_at=earliest_send_at,
        dispatched_at=dispatched_at,
        response_deadline=response_deadline,
        can_cancel=can_cancel,
        evidence=tuple(evidence),
    )
