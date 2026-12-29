"""Gather what a rule can see at one moment. The engine and the preview share this.

Nothing here writes. Every list has a limit, so one evaluation costs the same on a large
mesh as on a small one.
"""

from collections.abc import Collection, Iterable
from datetime import datetime, timedelta

from bunnyui.domain.command_routing import Operation
from bunnyui.domain.rule_catalog import ChannelOption, RuleRadio
from bunnyui.domain.rule_checks import MAX_HEARD_SECONDS
from bunnyui.domain.rule_definition import RequestAction, RuleDefinition
from bunnyui.domain.rule_events import (
    Budgets,
    Measurement,
    NodeFacts,
    SourceFacts,
    Transmission,
    World,
)
from bunnyui.domain.rule_limits import LEDGER_PERIOD
from bunnyui.storage.automation_gate import recent_utilization
from bunnyui.storage.command_routes import mqtt_only_nodes, radio_profile
from bunnyui.storage.command_tables import CommandRadioPacingRow, CommandRow
from bunnyui.storage.command_transactions import WAITING_COMMANDS
from bunnyui.storage.models import NodeProjection, RuntimeState
from bunnyui.storage.rule_tables import (
    NodeHeardRow,
    RuleAttemptRow,
    RuleCooldownRow,
    RuleRunRow,
    RuleRuntimeRow,
)
from bunnyui.storage.source_tables import NodeIdentityRow, SourceConfigurationRow, SourceHealthRow
from sqlalchemy import Select, func, or_, select
from sqlalchemy.orm import Session

MAX_CANDIDATES = 50
MAX_RADIOS = 64


def own_radio_ids(session: Session, *, connected: bool = False) -> frozenset[str]:
    """Return the IDs of BunnyUI's own Meshtastic radios, as their connections expect them.

    `connected` leaves out the radios whose connection is switched off.
    """
    settings = SourceConfigurationRow.settings
    statement = select(settings["expected_node_id"].astext).where(
        SourceConfigurationRow.kind == "direct"
    )
    if connected:
        statement = statement.where(settings["enabled"].as_boolean().is_(True))
    return frozenset(value.lower() for value in session.scalars(statement) if value)


def radio_facts(session: Session, network_id: str, now: datetime) -> tuple[SourceFacts, ...]:
    """Describe each radio of a network that could transmit, and why it cannot."""
    rows = session.scalars(
        select(SourceConfigurationRow)
        .where(
            SourceConfigurationRow.network_id == network_id,
            SourceConfigurationRow.kind == "direct",
        )
        .order_by(SourceConfigurationRow.id)
        .limit(MAX_RADIOS)
    ).all()
    waiting = {
        physical_id: count
        for physical_id, count in session.execute(
            select(CommandRow.physical_id, func.count())
            .where(WAITING_COMMANDS, CommandRow.rule_id.is_not(None))
            .group_by(CommandRow.physical_id)
        )
    }
    result: list[SourceFacts] = []
    for row in rows:
        profile = radio_profile(session, row)
        remote = radio_profile(session, row, mqtt_only=True)
        health = session.get(SourceHealthRow, row.id)
        physical = profile.physical_id
        pacing = session.get(CommandRadioPacingRow, physical)
        preset = health.payload.get("radio_modem_preset") if health is not None else None
        result.append(
            SourceFacts(
                id=row.id,
                name=profile.name,
                network_id=network_id,
                physical_id=physical,
                reason=profile.reason,
                hop_limit=profile.hop_limit,
                channels=profile.channel_indices,
                mqtt_reason=remote.reason,
                mqtt_channels=remote.channel_indices if remote.ready else (),
                modem_preset=preset if isinstance(preset, str) else None,
                channel_utilization=recent_utilization(health, now),
                held_until=pacing.held_until if pacing is not None else None,
                waiting_automated=waiting.get(physical, 0),
            )
        )
    return tuple(result)


def radio_options(session: Session) -> tuple[tuple[ChannelOption, ...], tuple[RuleRadio, ...]]:
    """Name the channels of each network, as the radios that are turned on report them."""
    rows = session.execute(
        select(
            SourceConfigurationRow.network_id,
            SourceConfigurationRow.id,
            SourceHealthRow.payload["radio_channel_names"],
            SourceHealthRow.payload["radio_hop_limit"],
        )
        .outerjoin(
            SourceHealthRow,
            (SourceHealthRow.id == SourceConfigurationRow.id)
            & (SourceHealthRow.generation == SourceConfigurationRow.generation),
        )
        .where(
            SourceConfigurationRow.kind == "direct",
            SourceConfigurationRow.settings["enabled"].as_boolean().is_(True),
        )
        .order_by(SourceConfigurationRow.id)
        .limit(MAX_RADIOS)
    )
    found: set[tuple[str, int, str]] = set()
    radios: list[RuleRadio] = []
    for network_id, source_id, reported, hop in rows:
        radios.append(
            RuleRadio(source_id, network_id, hop if type(hop) is int and 0 <= hop <= 7 else None)
        )
        names: dict[str, str] = reported or {}
        found.update((network_id, int(index), name) for index, name in names.items())
    return tuple(ChannelOption(*item) for item in sorted(found)), tuple(radios)


def recent_sends(
    session: Session, network_id: str, physical_ids: Collection[str], now: datetime
) -> tuple[Transmission, ...]:
    """List the automated sends that a limit can still need.

    A radio that moved to another network keeps its airtime and its intervals.
    """
    rows = session.scalars(
        select(RuleAttemptRow).where(
            RuleAttemptRow.decision == "send",
            RuleAttemptRow.at > now - LEDGER_PERIOD,
            or_(
                RuleAttemptRow.network_id == network_id,
                RuleAttemptRow.physical_id.in_(sorted(set(physical_ids))),
            ),
        )
    )
    return tuple(
        Transmission(
            Operation(row.operation or ""),
            row.physical_id or "",
            row.network_id,
            row.target_native_id or "",
            row.at,
            row.airtime_ms,
        )
        for row in rows
    )


def candidates(
    session: Session, network_id: str, action: RequestAction, now: datetime
) -> tuple[str, ...]:
    """Order possible targets, so that each gets its turn before any is asked again."""
    target = action.target
    if target.select == "trigger_node":
        return ()
    # A draft can hold any number. Its check names the problem.
    seconds = max(0, min(target.heard_within_seconds, MAX_HEARD_SECONDS))
    since = now - timedelta(seconds=seconds)
    last_request = (
        select(func.max(RuleAttemptRow.at))
        .where(
            RuleAttemptRow.decision == "send",
            RuleAttemptRow.target_id == NodeProjection.id,
            RuleAttemptRow.operation == action.operation.value,
        )
        .correlate(NodeProjection)
        .scalar_subquery()
    )
    statement = (
        select(NodeProjection.id)
        .outerjoin(NodeHeardRow, NodeHeardRow.node_id == NodeProjection.id)
        .where(NodeProjection.network_id == network_id, NodeProjection.protocol == "meshtastic")
        # Nodes that were not heard come last, but can still explain why nothing was sent.
        .order_by(
            func.coalesce(NodeHeardRow.heard_at >= since, False).desc(),
            last_request.asc().nulls_first(),
            NodeProjection.id,
        )
        .limit(MAX_CANDIDATES)
    )
    if target.select == "nodes":
        statement = statement.where(NodeProjection.id.in_(target.node_ids))
    elif target.select == "watched":
        statement = statement.where(NodeProjection.watched)
    else:
        statement = statement.where(NodeHeardRow.heard_at >= since)
    return tuple(session.scalars(statement))


def node_facts(session: Session, node_ids: Collection[str]) -> dict[str, NodeFacts]:
    if not node_ids:
        return {}
    remote = mqtt_only_nodes(session, node_ids)
    # Nothing else watches a radio whose connection is switched off.
    own = own_radio_ids(session, connected=True)
    rows = session.execute(
        select(NodeProjection, NodeIdentityRow, NodeHeardRow.heard_at)
        .join(NodeIdentityRow, NodeIdentityRow.id == NodeProjection.id)
        .outerjoin(NodeHeardRow, NodeHeardRow.node_id == NodeProjection.id)
        .where(NodeProjection.id.in_(sorted(node_ids)))
    )
    return {
        node.id: NodeFacts(
            id=node.id,
            name=node.name,
            native_id=f"!{identity.native_id:08x}"
            if identity.native_id is not None
            else f"meshcore:{identity.native_key}",
            network_id=node.network_id,
            protocol=node.protocol,
            watched=node.watched,
            own=identity.native_id is not None and f"!{identity.native_id:08x}" in own,
            conflicted=identity.identity_state == "conflicted",
            mqtt_only=node.id in remote,
            last_heard_at=heard_at,
            metrics={
                metric["name"]: Measurement(
                    float(metric["value"]),
                    datetime.fromisoformat(metric["received_at"])
                    if metric.get("received_at")
                    else None,
                )
                for metric in identity.metrics
            },
        )
        for node, identity, heard_at in rows
    }


def acted_runs(rule_id: str, since: datetime) -> Select[datetime]:
    """The same rolling window for enforcing and displaying a limit."""
    return select(RuleRunRow.started_at).where(
        RuleRunRow.rule_id == rule_id,
        RuleRunRow.outcome == "acted",
        RuleRunRow.started_at > since,
    )


def gather_world(
    session: Session,
    definition: RuleDefinition,
    now: datetime,
    *,
    rule_id: str | None,
    node_ids: Iterable[str] = (),
) -> World:
    """Read the state for one evaluation, with no rule history for an unsaved preview."""
    state, runtime = session.get(RuntimeState, 1), session.get(RuleRuntimeRow, 1)
    if state is None or runtime is None:
        raise RuntimeError("the rule engine state is missing")
    network_id = definition.scope.network_id
    selected = {
        index: candidates(session, network_id, action, now)
        for index, action in enumerate(definition.actions)
        if isinstance(action, RequestAction)
    }
    needed = {id for ids in selected.values() for id in ids} | set(node_ids)
    cooldowns = (
        {
            row.key: row.until
            for row in session.scalars(
                select(RuleCooldownRow).where(
                    RuleCooldownRow.rule_id == rule_id, RuleCooldownRow.until > now
                )
            )
        }
        if rule_id is not None
        else {}
    )
    transmits = definition.transmits
    sources = radio_facts(session, network_id, now) if transmits else ()
    physical_ids = [source.physical_id for source in sources]
    window = definition.policy.rate_limit_window
    acted_at = (
        tuple(
            session.scalars(
                acted_runs(rule_id, now - window)
                .order_by(RuleRunRow.started_at.desc())
                .limit(definition.policy.max_runs)
            )
        )
        if rule_id is not None and window is not None
        else ()
    )
    return World(
        now=now,
        budgets=Budgets(runtime.source_budget_ms, runtime.network_budget_ms),
        sources=sources,
        nodes=node_facts(session, needed),
        candidates=selected,
        recent=recent_sends(session, network_id, physical_ids, now) if transmits else (),
        cooldowns=cooldowns,
        automation_paused=runtime.automation_paused,
        transmissions_paused=state.transmissions_paused,
        fixture_mode=state.fixture_mode,
        acted_at=acted_at,
    )
