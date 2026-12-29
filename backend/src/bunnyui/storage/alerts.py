"""Store the default alerts of each network, and the alerts that a person adds.

An alert is an ordinary rule. `rule.alert` marks the ones that BunnyUI creates by itself, and
the state of the engine remembers which of them a person turned off.
"""

from collections import defaultdict
from datetime import datetime
from typing import cast
from uuid import uuid7

from bunnyui.domain.alerts import (
    DEFAULT_KINDS,
    Alert,
    Alerts,
    NewAlert,
    alert_definition,
    alert_detail,
    default_alert,
    default_kinds,
    is_alert,
    same_alert,
)
from bunnyui.domain.observations import Protocol
from bunnyui.domain.rule_checks import check_definition
from bunnyui.domain.rule_codec import decode_definition
from bunnyui.domain.rule_definition import RuleDefinition, RuleError
from bunnyui.domain.rule_views import MAX_RULES, RuleStatus
from bunnyui.storage.auth_tables import AuditRow
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.rule_changes import add_rule, enable_draft, lock_runtime, start
from bunnyui.storage.rule_notices import announce
from bunnyui.storage.rule_tables import RuleRow, RuleRuntimeRow, RuleVersionRow
from bunnyui.storage.source_tables import NetworkRow, SourceConfigurationRow
from sqlalchemy import func, select
from sqlalchemy.orm import Session


def _runtime(session: Session) -> RuleRuntimeRow:
    row = session.get(RuleRuntimeRow, 1)
    if row is None:
        raise RuleError("runtime_state_unavailable", 503)
    return row


def remember_choice(session: Session, rule: RuleRow, *, on: bool) -> None:
    """Keep what a person decided about a default alert, for the next network."""
    if rule.alert is None:
        return
    runtime = _runtime(session)
    others = {*runtime.alerts_off} - {rule.alert}
    runtime.alerts_off = sorted(others if on else {*others, rule.alert})
    close_empty_offer(session, rule)


def close_empty_offer(session: Session, changed: RuleRow) -> None:
    """End the offer when it could turn on nothing except the rule that changes now."""
    runtime = _runtime(session)
    if changed.alert and not any(row.id != changed.id for row in _offered(session, runtime)):
        runtime.alerts_offer = False


def _offered(session: Session, runtime: RuleRuntimeRow) -> list[RuleRow]:
    """List the default alerts that nobody has turned on, turned off, or changed yet."""
    rows = session.scalars(
        select(RuleRow)
        .where(
            RuleRow.alert.is_not(None),
            RuleRow.status == "disabled",
            RuleRow.latest_version == 0,
            RuleRow.revision == 1,
        )
        .order_by(RuleRow.id)
    )
    return [row for row in rows if row.alert not in runtime.alerts_off]


def add_default_alerts(
    session: Session, source: SourceConfigurationRow, actor: str, now: datetime
) -> None:
    """Give a network its default alerts when it gets its first connection.

    The caller holds the engine's state, and has just added this source to the network. A kind
    that a person turned off stays off, and so does every kind while the offer is open.
    """
    others = session.scalar(
        select(func.count())
        .select_from(SourceConfigurationRow)
        .where(
            SourceConfigurationRow.network_id == source.network_id,
            SourceConfigurationRow.id != source.id,
        )
    )
    network = session.get_one(NetworkRow, source.network_id)
    kinds = default_kinds(network.protocol)
    rules = session.scalars(select(RuleRow)).all()
    if (
        others
        or len(rules) + len(kinds) > MAX_RULES
        or any(row.alert and _network_of(row) == network.id for row in rules)
    ):
        return
    runtime = _runtime(session)
    for kind in kinds:
        definition = default_alert(kind, network.id, radio=source.kind != "mqtt")
        row = add_rule(session, definition, "template", actor, now, alert=kind)
        if not runtime.alerts_offer and kind not in runtime.alerts_off:
            enable_draft(session, row, actor, now)
        session.add(
            AuditRow(
                id=str(uuid7()),
                occurred_at=now,
                actor_id=actor,
                action="alert.default",
                target_id=row.id,
                result=row.status,
            )
        )
    announce(session)


def _network_of(row: RuleRow) -> str:
    return str(row.draft["scope"]["network_id"])


def _shown(session: Session) -> list[tuple[RuleRow, RuleDefinition]]:
    """List the rules that only show a notice, with what runs, or would run again.

    The default alerts come first.
    """
    result: list[tuple[RuleRow, RuleDefinition]] = []
    order = (RuleRow.alert.is_(None), RuleRow.created_at, RuleRow.id)
    for row in session.scalars(select(RuleRow).order_by(*order)):
        if row.latest_version == 0 and row.alert is None:
            # Unfinished work in the rule editor.
            continue
        version = (
            session.get(RuleVersionRow, (row.id, row.active_version))
            if row.active_version is not None
            else None
        )
        definition = decode_definition(version.definition if version is not None else row.draft)
        if is_alert(definition):
            result.append((row, definition))
    return result


def read_alerts(session: Session) -> Alerts:
    networks = {row.id: row.name for row in session.scalars(select(NetworkRow))}
    names: defaultdict[str, dict[str, str]] = defaultdict(dict)
    messages = False
    for source in session.scalars(
        select(SourceConfigurationRow).order_by(SourceConfigurationRow.id)
    ):
        messages = messages or source.kind == "direct"
        if source.settings.get("enabled"):
            names[source.network_id][source.id] = str(source.settings.get("name", source.id))
    shown = _shown(session)
    several = len({definition.scope.network_id for _, definition in shown}) > 1
    items: list[Alert] = []
    for row, definition in shown:
        scope = definition.scope
        sources = tuple(
            name
            for id, name in names[scope.network_id].items()
            if not scope.source_ids or id in scope.source_ids
        )
        items.append(
            Alert(
                id=row.id,
                revision=row.revision,
                name=definition.name,
                detail=alert_detail(definition, sources),
                status=cast(RuleStatus, row.status),
                network_name=networks.get(scope.network_id) if several else None,
            )
        )
    return Alerts(tuple(items), _runtime(session).alerts_offer, messages)


def add_alert(session: Session, alert: NewAlert, actor: str, now: datetime) -> str:
    """Turn on what a person asked for in every network that it concerns.

    An equal alert that already exists is turned on instead of added again.
    """
    lock_runtime(session)
    found: list[str] = []
    node_name, networks = _networks_for(session, alert)
    existing = _shown(session)
    for network_id in networks:
        definition = alert_definition(alert, network_id, node_name)
        equal = next((pair for pair in existing if same_alert(pair[1], definition)), None)
        if equal is None:
            row = add_rule(session, definition, "template", actor, now)
            enable_draft(session, row, actor, now)
        else:
            row = equal[0]
            if row.status != "enabled":
                _turn_on(session, *equal, actor, now)
        found.append(row.id)
    return found[0]


def _turn_on(
    session: Session, row: RuleRow, definition: RuleDefinition, actor: str, now: datetime
) -> None:
    """Run exactly this definition: the version that was paused, or else the draft."""
    if row.active_version is not None:
        start(session, row, row.active_version, definition, now)
    elif check_definition(definition, lambda _: None):
        raise RuleError("rule_not_valid", 409)
    else:
        enable_draft(session, row, actor, now)
    row.revision += 1
    row.updated_at, row.updated_by = now, actor
    remember_choice(session, row, on=True)


def _networks_for(session: Session, alert: NewAlert) -> tuple[str | None, list[str]]:
    if alert.node_id is not None:
        node = session.get(NodeProjection, alert.node_id)
        if node is None or node.protocol != Protocol.MESHTASTIC.value:
            raise RuleError("alert_radio_unknown", 404)
        name, networks = node.name, [node.network_id]
    else:
        name = None
        networks = list(
            session.scalars(
                select(NetworkRow.id)
                .where(
                    NetworkRow.protocol == Protocol.MESHTASTIC.value,
                    NetworkRow.id.in_(select(SourceConfigurationRow.network_id)),
                )
                .order_by(NetworkRow.id)
            )
        )
        if not networks:
            raise RuleError("alert_needs_connection", 409)
    if alert.event == "message":
        radios = set(
            session.scalars(
                select(SourceConfigurationRow.network_id).where(
                    SourceConfigurationRow.kind == "direct"
                )
            )
        )
        networks = [id for id in networks if id in radios]
        if not networks:
            raise RuleError("alert_needs_radio", 409)
    return name, networks


def answer_offer(session: Session, accept: bool, actor: str, now: datetime) -> None:
    """Turn the default alerts of an upgraded installation on, or leave them off.

    What a person already turned off or changed stays as it is.
    """
    runtime = lock_runtime(session)
    if not runtime.alerts_offer:
        raise RuleError("alerts_already_answered", 409)
    if accept:
        for row in _offered(session, runtime):
            _turn_on(session, row, decode_definition(row.draft), actor, now)
    else:
        running = set(session.scalars(select(RuleRow.alert).where(RuleRow.status == "enabled")))
        # A later network follows the same answer.
        runtime.alerts_off = sorted({*DEFAULT_KINDS} - running)
    runtime.alerts_offer = False
