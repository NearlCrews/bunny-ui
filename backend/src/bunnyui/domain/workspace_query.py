"""Reference workspace aggregation over a complete, explicit replay input."""

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import asdict, replace
from datetime import datetime

from bunnyui.domain.observations import Node, Source, utc_now
from bunnyui.domain.positions import (
    OverrideRemoval,
    select_position,
    valid_position,
)
from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    EVIDENCE_TYPES,
    FRESHNESS_THRESHOLDS,
    LINK_LIMIT,
    MQTT_HOP,
    NODE_LIMIT,
    POSITION_LIMIT,
    RECEPTION_LIMIT,
    REFERENCE_TIME,
    SENDER_LIMIT,
    TRAFFIC_LIMIT,
    Coverage,
    LinkRecord,
    PositionRecord,
    Reception,
    ReceptionRecord,
    ReplayBatch,
    SourceOption,
    Statistics,
    TimelineBucket,
    TimeRange,
    TopSender,
    Traffic,
    Workspace,
    WorkspaceBounds,
    WorkspaceLink,
    WorkspaceNode,
    WorkspaceOptions,
    WorkspaceQuery,
    WorkspaceSource,
)
from bunnyui.domain.workspace_rules import (
    SampleFold,
    heard_via,
    link_freshness_seconds,
    link_identity,
    timeline_edges,
    workspace_limitations,
)
from bunnyui.domain.workspace_rules import freshness as freshness
from bunnyui.domain.workspace_rules import position as position


def _independent_samples(rows: list[LinkRecord]) -> list[LinkRecord]:
    """Leave out neighbor reports that may repeat one cached reception.

    An identical SNR inside the reporter's cache horizon does not prove another
    reception. The horizon starts at the last independent sample and never slides,
    because a cached entry expires even when every report repeats it.
    """
    independent: list[LinkRecord] = []
    latest: dict[tuple[str, str, str], SampleFold] = {}
    for row in sorted(rows, key=lambda row: (row.observed_at, row.id)):
        if row.evidence == "reported_neighbor" and row.snr_db is not None:
            key = (row.transmitter, row.receiver, row.reporter)
            if not latest.setdefault(key, SampleFold()).add(
                row.observed_at, row.snr_db, row.report_interval_seconds
            ):
                continue
        independent.append(row)
    return independent


def build_workspace(
    cursor: str,
    nodes: tuple[Node, ...],
    sources: tuple[Source, ...],
    replay: ReplayBatch,
    query: WorkspaceQuery,
    *,
    removals: tuple[OverrideRemoval, ...] = (),
    fixture: bool = True,
    reference_time: datetime = REFERENCE_TIME,
    default_range: TimeRange = DEFAULT_RANGE,
    configured_networks: tuple[str, ...] = (),
    own: frozenset[str] = frozenset(),
) -> Workspace:
    f, period = query.filters, query.range
    f.validate_catalog(
        networks=frozenset(row.network_id for row in nodes) | frozenset(configured_networks),
        sources=frozenset(row.id for row in sources),
        nodes=frozenset(row.id for row in nodes),
    )
    connection_sets: dict[str, set[str]] = {}
    for source_id, connection in replay.connections:
        connection_sets.setdefault(source_id, set()).add(connection)
    connections = {
        source_id: f.connection
        if f.connection in values
        else next(iter(values))
        if len(values) == 1
        else "mixed"
        for source_id, values in connection_sets.items()
    }
    packets = {packet.id: packet for packet in replay.packets}
    catalog = {node.id: node for node in nodes}

    def observation_matches(
        source: str, connection: str, evidence: str, deliveries: tuple[tuple[str, str], ...] = ()
    ) -> bool:
        return any(
            (f.source is None or pair_source == f.source)
            and (f.connection is None or pair_connection == f.connection)
            for pair_source, pair_connection in (deliveries or ((source, connection),))
        ) and (f.evidence is None or evidence == f.evidence)

    eligible_receptions = [
        row
        for row in replay.receptions
        if period.since <= row.received_at < period.until
        # An excluded copy is never evidence, even if an adapter labeled it as such.
        and (f.evidence is None or row.counts_as_traffic)
        and observation_matches(row.source_id, row.connection, row.evidence)
    ]
    eligible_links = [
        row
        for row in replay.links
        if period.since <= row.observed_at < period.until
        and observation_matches(row.source_id, row.connection, row.evidence, row.deliveries)
    ]
    associated: set[str] = set()
    for row in eligible_receptions:
        packet = packets.get(row.packet)
        if packet is not None:
            associated.update(
                value
                for value in (packet.sender, packet.destination, row.receiver)
                if value is not None
            )
    for row in eligible_links:
        associated.update((row.transmitter, row.receiver, row.reporter))
    matching = {
        node.id
        for node in nodes
        if (f.protocol is None or node.protocol.value == f.protocol)
        and (f.network is None or node.network_id == f.network)
        and (f.node is None or node.id == f.node)
        and (f.watched is None or node.watched == f.watched)
        and (
            not f.search
            or f.search.casefold() in node.name.casefold()
            or f.search.casefold() in node.id.casefold()
        )
        and (
            (f.source is None and f.connection is None and f.evidence is None)
            or node.id in associated
        )
    }
    receptions = [
        row
        for row in eligible_receptions
        if (packet := packets.get(row.packet))
        and (f.protocol is None or packet.protocol == f.protocol)
        and (f.network is None or packet.network_id == f.network)
        and (
            any(value in matching for value in (packet.sender, packet.destination, row.receiver))
            or (
                f.node is None
                and f.watched is None
                and not f.search
                and not any(
                    value in catalog for value in (packet.sender, packet.destination, row.receiver)
                )
            )
        )
    ]
    grouped: dict[str, list[ReceptionRecord]] = defaultdict(list)
    last_heard: dict[str, datetime] = {}
    direct_at: dict[str, datetime] = {}
    radio_at: dict[str, datetime] = {}
    direct_snr: dict[str, list[float]] = defaultdict(list)
    for row in receptions:
        grouped[row.packet].append(row)
        if row.counts_as_traffic and row.updates_sender_last_heard:
            sender = packets[row.packet].sender
            last_heard[sender] = max(last_heard.get(sender, row.received_at), row.received_at)
            if row.connection != "mqtt" and not row.via_mqtt:
                radio_at[sender] = max(radio_at.get(sender, row.received_at), row.received_at)
            if row.evidence == "local_reception":
                direct_at[sender] = max(direct_at.get(sender, row.received_at), row.received_at)
                if row.snr_db is not None:
                    direct_snr[sender].append(row.snr_db)

    selected_links = [
        row
        for row in eligible_links
        if any(value in matching for value in (row.transmitter, row.receiver, row.reporter))
        and all(value in catalog for value in (row.transmitter, row.receiver, row.reporter))
        and catalog[row.transmitter].protocol == catalog[row.receiver].protocol
        and catalog[row.transmitter].network_id == catalog[row.receiver].network_id
        and (f.protocol is None or catalog[row.transmitter].protocol.value == f.protocol)
        and (f.network is None or catalog[row.transmitter].network_id == f.network)
    ]
    link_groups: dict[tuple[str, str, str, str, str], list[LinkRecord]] = defaultdict(list)
    for row in selected_links:
        link_groups[
            (row.transmitter, row.receiver, row.reporter, row.source_id, row.evidence)
        ].append(row)
    links: list[WorkspaceLink] = []
    for key, samples in sorted(link_groups.items()):
        transmitter, receiver, reporter, source_id, evidence = key
        newest = max(samples, key=lambda row: (row.observed_at, row.id))
        independent = _independent_samples(samples)
        signals = [row.snr_db for row in independent if row.snr_db is not None]
        threshold = link_freshness_seconds(newest.evidence, newest.report_interval_seconds)
        links.append(
            WorkspaceLink(
                link_identity(key),
                transmitter,
                receiver,
                reporter,
                source_id,
                evidence,
                sum(signals) / len(signals) if signals else None,
                newest.observed_at,
                len(independent),
                len(signals),
                freshness(newest.observed_at, period.until, threshold),
                newest.provenance,
                len(samples) - len(independent),
                threshold,
            )
        )
    # Bound nodes first. Never return a link whose transmitter, receiver, or reporter
    # is missing from this response, even when its matching endpoint exceeded the cap.
    needed_nodes = set(matching)
    for link in links:
        needed_nodes.update((link.transmitter, link.receiver, link.reporter))
    # The links of the person's own radios come first, whether or not a selector matches
    # those radios. When everything fits, this order changes nothing.
    included: set[str] = set()
    chosen: set[str] = set()

    def choose(link: WorkspaceLink) -> None:
        missing = {link.transmitter, link.receiver, link.reporter} - included
        if len(included) + len(missing) <= NODE_LIMIT and len(chosen) < LINK_LIMIT:
            included.update(missing)
            chosen.add(link.id)

    for link in links:
        if link.transmitter in own or link.receiver in own:
            choose(link)
    for node_id in sorted(matching):
        if len(included) < NODE_LIMIT:
            included.add(node_id)
    for link in links:
        if link.id not in chosen and not included.isdisjoint(
            (link.transmitter, link.receiver, link.reporter)
        ):
            choose(link)
    visible_links = [link for link in links if link.id in chosen]

    positions: dict[str, list[PositionRecord]] = defaultdict(list)
    for row in replay.positions:
        positions[row.node].append(row)
    removal_groups: dict[str, list[OverrideRemoval]] = defaultdict(list)
    for removal in removals:
        removal_groups[removal.node].append(removal)
    workspace_nodes: list[WorkspaceNode] = []
    positioned_matching = 0
    for node_id in sorted(matching | included):
        node = catalog[node_id]
        selection = select_position(
            positions[node.id], until=period.until, removals=removal_groups[node.id]
        )
        current = (
            position(selection.effective, period.until) if selection.effective is not None else None
        )
        if node_id in matching and current is not None:
            positioned_matching += 1
        if node_id not in included:
            continue
        heard = last_heard.get(node.id)
        via = heard_via(heard, direct_at.get(node.id), radio_at.get(node.id))
        signals = direct_snr[node.id] if via == "direct" else []
        workspace_nodes.append(
            WorkspaceNode(
                node.id,
                node.name,
                node.protocol.value,
                node.network_id,
                node.source_id,
                node.watched,
                current,
                tuple(
                    position(row, period.until)
                    for row in selection.history
                    if period.since <= (row.received_at or row.observed_at) and valid_position(row)
                )[:POSITION_LIMIT],
                heard,
                freshness(heard, period.until, FRESHNESS_THRESHOLDS["node_seconds"]),
                node.id not in matching,
                position(selection.latest_automatic, period.until)
                if selection.latest_automatic is not None
                and selection.latest_automatic != selection.effective
                else None,
                selection.reason,
                heard_via=via,
                heard_snr_db=sum(signals) / len(signals) if signals else None,
            )
        )

    traffic: list[Traffic] = []
    first_counting: list[datetime] = []
    for packet_id, copies in grouped.items():
        packet = packets[packet_id]
        copies.sort(key=lambda row: (row.counts_as_traffic, row.received_at, row.id), reverse=True)
        counting = [row for row in copies if row.counts_as_traffic]
        if counting:
            first_counting.append(min(row.received_at for row in counting))
        traffic.append(
            Traffic(
                packet.id,
                packet.protocol,
                packet.network_id,
                packet.sender,
                packet.destination,
                packet.packet_id,
                packet.packet_type,
                (counting[0] if counting else copies[0]).received_at,
                bool(counting),
                len(counting),
                len(copies),
                len(copies) - len(counting),
                (),
                len(copies) > RECEPTION_LIMIT,
                packet.provenance,
            )
        )
    traffic.sort(key=lambda row: (row.received_at, row.id), reverse=True)
    # Totals and ordering use every group. Only returned rows need reception DTOs.
    visible_traffic = tuple(
        replace(
            packet,
            receptions=tuple(
                Reception(**{key: value for key, value in asdict(row).items() if key != "packet"})
                for row in grouped[packet.id][:RECEPTION_LIMIT]
            ),
        )
        for packet in traffic[:TRAFFIC_LIMIT]
    )
    timeline = _timeline(receptions, first_counting, period)
    senders = Counter(row.sender for row in traffic if row.counts_as_traffic and row.sender)
    most = sorted(senders.items(), key=lambda row: (-row[1], row[0]))[:SENDER_LIMIT]
    source_ids = {row.source_id for row in receptions} | {
        source
        for row in selected_links
        for source, connection in row.deliveries
        if (f.source is None or source == f.source)
        and (f.connection is None or connection == f.connection)
    }
    selected_sources = tuple(
        WorkspaceSource(
            row.id,
            row.name,
            row.protocol.value,
            row.state,
            row.capabilities,
            connections.get(row.id, "unknown"),
        )
        for row in sources
        if (f.source is None or row.id == f.source)
        and (f.protocol is None or row.protocol.value == f.protocol)
        and (f.connection is None or f.connection in connection_sets.get(row.id, set()))
    )
    coverage = tuple(
        Coverage(
            row.source_id,
            max(row.since, period.since),
            min(row.until, period.until),
            row.state,
            row.note,
            row.dropped_count,
        )
        for row in replay.coverage
        if row.source_id in {source.id for source in selected_sources}
        and row.since < period.until
        and row.until > period.since
    )
    return Workspace(
        cursor,
        utc_now(),
        fixture,
        reference_time,
        period,
        default_range,
        f,
        WorkspaceOptions(
            tuple(sorted({row.protocol.value for row in nodes})),
            tuple(sorted({row.network_id for row in nodes} | set(configured_networks))),
            tuple(SourceOption(row.id, row.name) for row in sources),
            tuple(sorted({value for values in connection_sets.values() for value in values})),
            EVIDENCE_TYPES,
        ),
        tuple(workspace_nodes),
        selected_sources,
        tuple(visible_links),
        visible_traffic,
        Statistics(
            len(matching),
            positioned_matching,
            len(first_counting),
            sum(bucket.receptions for bucket in timeline),
            sum(bucket.excluded_observations for bucket in timeline),
            # Count across sources: a cached value is no more independent when another
            # source delivers it first, although each source has its own link.
            len(_independent_samples([row for row in selected_links if row.evidence != MQTT_HOP])),
            len(source_ids),
        ),
        timeline,
        tuple(TopSender(*row) for row in most),
        coverage,
        WorkspaceBounds(
            NODE_LIMIT,
            LINK_LIMIT,
            TRAFFIC_LIMIT,
            len(needed_nodes),
            len(links),
            len(traffic),
            len(needed_nodes) > len(included),
            len(visible_links) < len(links),
            len(traffic) > TRAFFIC_LIMIT,
        ),
        workspace_limitations(fixture),
        dict(FRESHNESS_THRESHOLDS),
    )


def _timeline(
    receptions: list[ReceptionRecord], first_counting: list[datetime], period: TimeRange
) -> tuple[TimelineBucket, ...]:
    edges = timeline_edges(period)
    count = len(edges) - 1
    logical_counts, reception_counts, excluded_counts = [0] * count, [0] * count, [0] * count
    for at in first_counting:
        logical_counts[bisect_right(edges, at) - 1] += 1
    for row in receptions:
        counts = reception_counts if row.counts_as_traffic else excluded_counts
        counts[bisect_right(edges, row.received_at) - 1] += 1
    return tuple(
        TimelineBucket(
            edges[index],
            edges[index + 1],
            logical_counts[index],
            reception_counts[index],
            excluded_counts[index],
        )
        for index in range(count)
    )
