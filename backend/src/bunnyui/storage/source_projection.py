"""Project source lifecycle, coverage, enrollment, and saved-position changes."""

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.observations import Protocol, utc_now
from bunnyui.domain.sources import SourceHealth, mesh_node_id
from bunnyui.domain.workspace import PositionRecord, ReplayBatch
from bunnyui.storage.fleet_evidence import Identity, bound_identity
from bunnyui.storage.ingest_tables import IngestionReceiptRow
from bunnyui.storage.ingestion import ensure_meshtastic_node
from bunnyui.storage.ingestion_maintenance import mark_changed_interval, record_drop_coverage
from bunnyui.storage.meshcore_ingestion import ensure_meshcore_node
from bunnyui.storage.models import CommittedWork, NodeProjection, RuntimeState, SourceProjection
from bunnyui.storage.replay import ReplayPosition, encode_replay
from bunnyui.storage.source_state import DELETED
from bunnyui.storage.source_tables import (
    NodeIdentityRow,
    PositionRemovalRow,
    SourceCheckRow,
    SourceConfigurationRow,
    SourceCoverageRow,
    SourceGenerationRow,
    SourceHealthRow,
    SourceSettingsRow,
)
from bunnyui.storage.sources import RADIO_KINDS
from sqlalchemy import select
from sqlalchemy.orm import Session

EventData = dict[str, str | bool | int]
UNCERTAIN_NOTE = "Gateway attribution uncertain since the last verified radio probe."


def _source(session: Session, row: SourceConfigurationRow, state: str) -> None:
    protocol, capabilities = Protocol.MESHTASTIC, ("observe",)
    if row.kind == "meshcore":
        protocol = Protocol.MESHCORE
        capabilities = MeshCoreSettings(**row.settings).capabilities
    session.merge(
        SourceProjection(
            id=row.id,
            name=row.settings["name"],
            protocol=protocol.value,
            state=state,
            capabilities=list(capabilities),
        )
    )
    session.flush()


_PACKET_LOG_NOTES = {
    "packet_log_unobserved": (
        "Repeater verified; no packet log line has been observed this session."
    ),
    "packet_log_invalid": (
        "MeshCore radio verified; packet log records arrived, but none could be decoded."
    ),
}
# An incomplete contact list limits stored metadata. It says nothing about reception.
_CONTACT_CATALOG_NOTES = {
    "contact_catalog_partial": (
        "MeshCore radio session verified; its contact list has missing or unreadable records."
    ),
    "contact_catalog_unavailable": (
        "MeshCore radio session verified; the radio did not provide its contact list."
    ),
    "contact_catalog_interrupted": (
        "MeshCore radio session verified; its contact list ended before it was complete."
    ),
}


def meshcore_coverage(
    settings: MeshCoreSettings, health: dict[str, Any], coverage: str
) -> tuple[str, str]:
    """Keep a verified session separate from evidence that packets are collected."""
    if coverage == "gap":
        return coverage, "MeshCore radio or gateway is unavailable; observation coverage has a gap."
    if not settings.observes_traffic:
        return "limited", "Repeater status verified; this source does not collect packet traffic."
    code = health.get("code")
    if code in _PACKET_LOG_NOTES:
        return "limited", _PACKET_LOG_NOTES[code]
    if coverage == "limited":
        return coverage, "MeshCore transport is limited; RF coverage is unknown."
    if code in _CONTACT_CATALOG_NOTES:
        return "limited", _CONTACT_CATALOG_NOTES[code]
    return coverage, "MeshCore radio session verified; RF coverage is unknown."


def _coverage(session: Session, source: str, at: datetime, state: str, note: str) -> None:
    previous = session.scalar(
        select(SourceCoverageRow)
        .where(
            SourceCoverageRow.source_id == source,
            SourceCoverageRow.kind == "timeline",
        )
        .order_by(
            SourceCoverageRow.until.desc(),
            SourceCoverageRow.since.desc(),
            SourceCoverageRow.id.desc(),
        )
        .limit(1)
    )
    if previous is not None and at < previous.until:
        return
    # Every branch below adds coverage from the end of the previous interval up to now. A new
    # interval can begin exactly on the hour, so the mark includes that instant.
    start = previous.until if previous is not None else at
    mark_changed_interval(session, start, at + timedelta(microseconds=1), source_id=source)
    if previous is not None:
        if at - previous.until > timedelta(seconds=90):
            session.add(
                SourceCoverageRow(
                    id=str(uuid4()),
                    source_id=source,
                    since=previous.until,
                    until=at,
                    # Nobody reported a stop. The source can have collected without us.
                    state="unknown",
                    note="Collector heartbeat missing; observation coverage is unknown.",
                )
            )
        elif previous.state == state and previous.note == note:
            previous.until = at
            return
        else:
            previous.until = at
    session.add(
        SourceCoverageRow(
            id=str(uuid4()),
            source_id=source,
            since=at,
            until=at,
            state=state,
            note=note,
        )
    )


# A new session or changed settings do not make a busy channel quiet. The time ends the value.
_UTILIZATION = ("radio_channel_utilization", "radio_channel_utilization_at")


def _stopped_health(observed: dict[str, Any], reported: dict[str, Any]) -> dict[str, Any]:
    """Overlay a supervisor's final status on its stopped collector's last observations.

    The supervisor knows why the session ended, but it never counted any packets.
    """
    return {
        **reported,
        **observed,
        **{key: reported[key] for key in ("state", "code", "note", "transport")},
        "probe_active": False,
        "probe_coverage_limited": False,
    }


def _settings(
    session: Session, source: str, at: datetime, health: dict[str, Any], key: str | None
) -> None:
    """Remember when a verified radio reported other settings, or when another one answered."""
    previous = session.scalar(
        select(SourceSettingsRow)
        .where(SourceSettingsRow.source_id == source)
        .order_by(SourceSettingsRow.since.desc())
        .limit(1)
    )
    found = SourceSettingsRow(
        source_id=source,
        since=at,
        radio_id=health.get("radio_node_id"),
        settings=health.get("radio_modem_preset"),
        settings_key=key,
    )
    if previous is not None and (
        at <= previous.since
        or (found.radio_id, found.settings, found.settings_key)
        == (previous.radio_id, previous.settings, previous.settings_key)
    ):
        return
    session.add(found)


def _remember_verified_radio(
    session: Session, source: SourceConfigurationRow, health: dict[str, Any], at: datetime
) -> None:
    """Keep the exact identity when this source later disconnects or is reassigned."""
    if source.kind not in RADIO_KINDS or not health.get("radio_verified_at"):
        return
    field = "expected_node_id" if source.kind == "direct" else "expected_public_key"
    target = bound_identity(
        source.kind, source.network_id, source.settings.get(field), health.get("radio_node_id")
    )
    if target is None or target.native_id is None:
        return
    generation = session.get(SourceGenerationRow, (source.id, source.generation))
    if (
        generation is None
        or generation.revision != source.revision
        or generation.network_id != source.network_id
        or not generation.started_at <= datetime.fromisoformat(health["radio_verified_at"]) <= at
    ):
        return
    remember_radio_identity(session, target, source.id)


def remember_radio_identity(session: Session, target: Identity, source_id: str) -> None:
    """Project a verified source identity without inventing a reception or trust claim."""
    if target.native_id is None:
        return
    if target.protocol == "meshtastic":
        ensure_meshtastic_node(session, target.network_id, int(target.native_id[1:], 16), source_id)
    else:
        ensure_meshcore_node(session, target.network_id, target.native_id, source_id)


def _health(session: Session, payload: dict[str, Any]) -> EventData:
    source_id, generation = payload["source_id"], payload["generation"]
    source = session.get(SourceConfigurationRow, source_id)
    if (
        source is None
        or source.generation != generation
        or source.revision != payload["revision"]
        or not source.settings["enabled"]
    ):
        return {"source_id": source_id, "status": "superseded"}
    at = datetime.fromisoformat(payload["occurred_at"])
    previous = session.get(SourceHealthRow, source_id)
    if (
        previous is not None
        and not previous.payload.get("_loss_only")
        and previous.occurred_at > at
    ):
        return {"source_id": source_id, "status": "superseded"}
    health = dict(payload["health"])
    # Only the history of the settings keeps this key, so no view of the health can show it.
    settings_key = health.pop("radio_settings_key", None)
    generation_verified_at = health.get("radio_verified_at")
    if (
        source.kind in RADIO_KINDS
        and health["state"] == "contended"  # Only a supervisor reports this state.
        and previous is not None
        and previous.generation == generation
    ):
        health = _stopped_health(previous.payload, health)
    health["_projection_dropped"] = (
        previous.payload.get("_projection_dropped", 0) if previous is not None else 0
    )
    for key in ("_recorded_loss", "_projection_limited_until"):
        if previous is not None and key in previous.payload:
            health[key] = previous.payload[key]
    if source.kind in RADIO_KINDS and previous is not None:
        # Retired sessions can describe their old outage, but their firmware cannot
        # supply the version of a new generation or of another radio.
        if (
            previous.generation == generation
            and health.get("radio_firmware") is None
            and health.get("radio_node_id") in {None, previous.payload.get("radio_node_id")}
        ):
            health["radio_firmware"] = previous.payload.get("radio_firmware")
            health["radio_firmware_reported_at"] = previous.payload.get(
                "radio_firmware_reported_at"
            )
        for key in (
            "radio_node_id",
            "radio_verified_at",
            "failure_detected_at",
            *_UTILIZATION,
        ):
            if health.get(key) is None:
                health[key] = previous.payload.get(key)
    session.merge(
        SourceHealthRow(
            id=source_id,
            generation=generation,
            payload=health,
            occurred_at=at,
        )
    )
    _source(session, source, health["state"])
    _remember_verified_radio(session, source, payload["health"], at)
    active = health["state"] == "subscribed" or (
        source.kind != "mqtt" and health["state"] == "connected"
    )
    # Only a radio that finished its configuration has reported its settings. A probe reads
    # them again, so until its end they are neither known nor changed.
    if (
        source.kind == "direct"
        and health["state"] == "connected"
        and not health.get("probe_active")
    ):
        _settings(session, source_id, at, health, settings_key)
    limited_until = health.get("_projection_limited_until")
    # Recent projection loss qualifies active collection; it cannot hide an outage.
    limited = health["state"] == "limited" or (
        active and isinstance(limited_until, str) and at < datetime.fromisoformat(limited_until)
    )
    coverage = "limited" if limited else "connected" if active else "gap"
    note = (
        "Collection has recorded dropped observations."
        if limited
        else "MQTT subscription active; RF coverage is unknown."
        if coverage == "connected"
        else "Waiting for MQTT subscription confirmation."
        if health["state"] == "connected"
        else "MQTT subscription is unavailable."
    )
    if source.kind == "direct":
        if limited and health.get("probe_coverage_limited"):
            note = "Local radio probe active; reception classification is conservative."
        elif limited and health.get("radio_time_untrusted"):
            note = (
                "Radio-reported reception time is unavailable or implausible; "
                "classification is limited."
            )
        elif limited:
            note = "Direct radio transport is limited; RF coverage is unknown."
        elif coverage == "connected":
            note = "Direct radio session verified; RF coverage is unknown."
        else:
            note = "Direct radio or gateway is unavailable; observation coverage has a gap."
    elif source.kind == "meshcore":
        coverage, note = meshcore_coverage(MeshCoreSettings(**source.settings), health, coverage)
    if (
        source.kind in RADIO_KINDS
        and health["state"] == "upstream_unavailable"
        and generation_verified_at
    ):
        verified = datetime.fromisoformat(generation_verified_at)
        detected = datetime.fromisoformat(health.get("failure_detected_at") or at.isoformat())
        id = str(
            uuid5(
                NAMESPACE_URL,
                f"hoptrellis:uncertain:{source_id}:{generation}:{verified.isoformat()}",
            )
        )
        until = max(verified, min(at, detected))
        earlier = session.get(SourceCoverageRow, id)
        # A repeated report can also shorten the interval that an earlier one recorded.
        changed_until = max(until, earlier.until) if earlier is not None else until
        shortened = until < changed_until
        if not shortened:
            mark_changed_interval(session, verified, changed_until, source_id=source_id)
        session.merge(
            SourceCoverageRow(
                id=id,
                source_id=source_id,
                kind="uncertainty",
                since=verified,
                until=until,
                state="unknown",
                dropped_count=0,
                note=UNCERTAIN_NOTE,
            )
        )
        if shortened:
            # Only the stored result shows which days no longer have any coverage.
            mark_changed_interval(session, verified, changed_until, source_id=source_id)
    _coverage(session, source_id, at, coverage, note)
    return {"source_id": source_id, "state": health["state"]}


def _enroll(session: Session, payload: dict[str, Any]) -> EventData:
    source = session.get(SourceConfigurationRow, payload["source_id"])
    if source is None:
        return {"source_id": payload["source_id"], "status": "superseded"}
    # Enrollment retains the network selected at submission, even after reassignment.
    network, native = payload["network_id"], payload["native_id"]
    node_id = mesh_node_id(network, native)
    if session.get(SourceProjection, source.id) is None:
        _source(session, source, "disabled" if not source.settings["enabled"] else "connecting")
    node = session.get(NodeProjection, node_id)
    if node is None:
        node = NodeProjection(
            id=node_id,
            name=f"!{native:08x}",
            protocol="meshtastic",
            network_id=network,
            source_id=source.id,
            watched=True,
        )
        session.add(node)
    else:
        node.watched = True
    if session.get(NodeIdentityRow, node_id) is None:
        session.add(
            NodeIdentityRow(
                id=node_id,
                network_id=network,
                native_id=native,
                public_key=None,
                identity_state="unverified",
                notes=["mqtt_identity_claim_unverified"],
                metadata_at=None,
                metrics=[],
            )
        )
    return {"node_id": node_id, "watched": True}


def _check(session: Session, payload: dict[str, Any]) -> EventData:
    row = session.get(SourceCheckRow, payload["check_id"])
    if row is None or row.result["state"] != "queued":
        return {"check_id": payload["check_id"], "status": "superseded"}
    source = session.get(SourceConfigurationRow, row.source_id)
    state, code = payload["state"], payload.get("code")
    if source is None or source.revision != row.revision or payload["revision"] != row.revision:
        state, code = "superseded", "revision_changed"
    elif row.expires_at <= utc_now():
        state, code = "expired", "check_expired"
    row.result = {"state": state, "code": code}
    return {"check_id": row.id, "source_id": row.source_id, "state": state}


def _override(session: Session, work: CommittedWork) -> EventData:
    data = work.payload
    at = datetime.fromisoformat(data["received_at"])
    if data["longitude"] is None:
        session.add(PositionRemovalRow(id=str(work.id), node_id=data["node_id"], occurred_at=at))
    else:
        record = PositionRecord(
            str(work.id),
            data["node_id"],
            data["longitude"],
            data["latitude"],
            None,
            at,
            "operator_override",
            received_at=at,
        )
        session.add(
            ReplayPosition(
                id=record.id,
                node=record.node,
                observed_at=at,
                payload=encode_replay(ReplayBatch(positions=(record,)))["positions"][0],
            )
        )
    return {"node_id": data["node_id"], "removed": data["longitude"] is None}


def _deleted(session: Session, source_id: str, at: datetime) -> EventData:
    """Take a source out of every list. Its history still needs its name."""
    health = session.get(SourceHealthRow, source_id)
    if health is not None:
        session.delete(health)
    source = session.get(SourceProjection, source_id)
    if source is not None:
        source.state = DELETED
        _coverage(session, source_id, at, "gap", "Configured observation source is unavailable.")
    return {"source_id": source_id, "state": DELETED}


def project_source_work(session: Session, work: CommittedWork) -> tuple[str, EventData] | None:
    if work.kind == "mqtt.source.changed":
        row = session.get(SourceConfigurationRow, work.payload["source_id"])
        if row is None:
            if work.payload.get("deleted"):
                return work.kind, _deleted(session, work.payload["source_id"], work.created_at)
            return work.kind, {"status": "superseded"}
        state = "connecting" if row.settings["enabled"] else "disabled"
        now = work.created_at
        _source(session, row, state)
        previous = session.get(SourceHealthRow, row.id)
        health = asdict(SourceHealth(state=state))
        health["_projection_dropped"] = (
            previous.payload.get("_projection_dropped", 0) if previous else 0
        )
        for key in ("_recorded_loss", "_projection_limited_until"):
            if previous is not None and key in previous.payload:
                health[key] = previous.payload[key]
        if previous is not None and previous.payload.get("radio_node_id") in (
            None,
            row.settings.get("expected_node_id"),
        ):
            health.update({key: previous.payload.get(key) for key in _UTILIZATION})
        session.merge(
            SourceHealthRow(id=row.id, generation=row.generation, payload=health, occurred_at=now)
        )
        _coverage(session, row.id, now, "gap", "Configured observation source is unavailable.")
        return work.kind, {"source_id": row.id, "revision": row.revision}
    if work.kind == "mqtt.source.health":
        return work.kind, _health(session, work.payload)
    if work.kind == "mqtt.source.gap":
        payload = work.payload
        state = session.get(RuntimeState, 1)
        if state is None or str(state.epoch) != payload["restore_epoch"]:
            return work.kind, {"status": "superseded"}
        source_id = payload["source_id"]
        source = session.get(SourceConfigurationRow, source_id)
        if source is None:
            return work.kind, {"status": "superseded"}
        since = datetime.fromisoformat(payload["since"])
        until = datetime.fromisoformat(payload["until"])
        mark_changed_interval(session, since, until, source_id=source_id)
        session.add(
            SourceCoverageRow(
                id=payload["gap_id"],
                source_id=source_id,
                kind="loss",
                since=since,
                until=until,
                state="gap",
                note="Observation loss: " + payload["reason"],
                dropped_count=payload["count"],
            )
        )
        row = session.get(SourceHealthRow, source_id)
        if row is None:
            row = SourceHealthRow(
                id=source_id,
                generation=source.generation,
                payload={**asdict(SourceHealth()), "_loss_only": True},
                occurred_at=utc_now(),
            )
            session.add(row)
        row.payload = {
            **row.payload,
            "_recorded_loss": row.payload.get("_recorded_loss", 0) + payload["count"],
        }
        return work.kind, {"source_id": source_id, "dropped": payload["count"]}
    if work.kind == "mqtt.node.enroll":
        return "mqtt.node.enrolled", _enroll(session, work.payload)
    if work.kind == "mqtt.source.check.finished":
        return work.kind, _check(session, work.payload)
    if work.kind == "node.position.override":
        return "node.position.overridden", _override(session, work)
    return None


def project_ingestion_drop(session: Session, receipt_id: str, queued_at: datetime) -> None:
    """Record one dropped observation at its place in the source's admission order.

    A delayed projector must not date coverage by its own clock. Reports that were
    queued before projection, but not yet applied, would then appear out of date. A record
    refused for its age or for storage also leaves a loss at its own receive time.
    """
    receipt = session.get(IngestionReceiptRow, receipt_id)
    if receipt is None:
        return
    record_drop_coverage(session, receipt)
    health = session.get(SourceHealthRow, receipt.source_id)
    if health is None:
        health = SourceHealthRow(
            id=receipt.source_id,
            generation=receipt.generation,
            payload={**asdict(SourceHealth(state="limited")), "_loss_only": True},
            occurred_at=utc_now(),
        )
        session.add(health)
    health.payload = {
        **health.payload,
        "_projection_dropped": health.payload.get("_projection_dropped", 0) + 1,
        "_projection_limited_until": (utc_now() + timedelta(seconds=60)).isoformat(),
    }
    # Dropping queued work does not prove that an inactive transport recovered.
    if health.payload["state"] in {"subscribed", "connected", "limited"}:
        _coverage(
            session,
            receipt.source_id,
            queued_at,
            "limited",
            "Collection has recorded dropped observations.",
        )


def expire_checks(session: Session) -> tuple[EventData, ...]:
    now = utc_now()
    result: list[EventData] = []
    for row in session.scalars(
        select(SourceCheckRow).where(SourceCheckRow.result["state"].astext == "queued").limit(128)
    ):
        source = session.get(SourceConfigurationRow, row.source_id)
        if source is None or source.revision != row.revision:
            row.result = {"state": "superseded", "code": "revision_changed"}
        elif row.expires_at <= now:
            row.result = {"state": "expired", "code": "check_expired"}
        else:
            continue
        result.append(
            {"check_id": row.id, "source_id": row.source_id, "state": row.result["state"]}
        )
    return tuple(result)
