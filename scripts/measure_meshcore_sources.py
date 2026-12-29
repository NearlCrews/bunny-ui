"""Check three MeshCore source modes beside MQTT and direct Meshtastic collection.

Every run builds a fresh owned Docker stack, broker, and set of fictional radios, and
removes them afterward. It accepts no endpoint, credential, or existing stack.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import platform
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType
from typing import Any, cast
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "backend/src")]

from bunnyui.domain.direct_sources import DirectSettings  # noqa: E402
from bunnyui.domain.meshcore_sources import MeshCoreSettings, MeshCoreSourceType  # noqa: E402
from bunnyui.domain.sources import MqttSettings  # noqa: E402
from bunnyui.domain.workspace import (  # noqa: E402
    Workspace,
    WorkspaceFilters,
    WorkspaceQuery,
)
from bunnyui.runtime.config import read_secret_file  # noqa: E402
from bunnyui.services.sources import SourceService  # noqa: E402
from bunnyui.storage.database import Database  # noqa: E402
from bunnyui.storage.ingest_tables import ObservationHistoryRow  # noqa: E402
from bunnyui.storage.meshcore_ingestion import meshcore_node_id  # noqa: E402
from bunnyui.storage.observations import PostgresObservationRepository  # noqa: E402
from bunnyui.storage.source_tables import NodeIdentityRow  # noqa: E402
from bunnyui.storage.sources import PostgresSourceRepository  # noqa: E402
from sqlalchemy import select  # noqa: E402

from deploy.direct_fixture import (  # noqa: E402
    FIRST_NODE,
    FIRST_PORT,
    DirectFixture,
    owned_radios,
)
from deploy.fixture import HarnessError, Stack, initialize, load  # noqa: E402
from deploy.meshcore_fixture import (  # noqa: E402
    CLI_QUERIES,
    MODES,
    owned_meshcore_radios,
    public_key,
)
from deploy.meshcore_fixture import FIRST_PORT as MESHCORE_FIRST_PORT  # noqa: E402
from deploy.mqtt_fixture import BrokerFixture, owned_broker  # noqa: E402
from scripts.measure_direct_sources import (  # noqa: E402
    MQTT_PACKETS,
    attach,
    children,
    container,
    counts,
    database_for,
    docker,
    health,
    probe,
    publish,
    remaining_resources,
    service_for,
)
from scripts.measurement_provenance import (  # noqa: E402
    ProvenanceError,
    ProvenanceManifest,
    collect_manifest,
    diff_file_maps,
    is_excluded,
    summary_hashes,
)

DEFAULT_OUTPUT_RELATIVE = Path(".cache/bunny-ui/meshcore-source-resources.json")
OUTPUT = ROOT / DEFAULT_OUTPUT_RELATIVE
ACTOR = "synthetic-meshcore"
ACTIVE_MQTT = "synthetic-m3c-mqtt"
CHECK_ONLY_MQTT = "synthetic-m3c-check-only"
DIRECT = "synthetic-m3c-direct"
ACTIVE_COLLECTORS = 5
CONCURRENT_CHECKS = 2
ADVERTS = 5
# The direct fixture sends one live packet and one cached record that is stored once.
DIRECT_LIVE, DIRECT_CACHED = 1, 1
ADVERT_KEY = public_key(10)
ADVERT_NAME = "Fictional ridge"
VERIFIED_BASIS = "Advertisement signature verified for the sender key. "

type Fixture = BrokerFixture | DirectFixture
type RadioStats = dict[str, dict[str, int]]


class TrialError(HarnessError):
    """A failed expectation, described by fixed text that is safe to record."""


@dataclass(frozen=True)
class MeshCoreCase:
    """What one source mode must report, stated independently of the application."""

    mode: str
    name: str
    adverts: int
    capabilities: tuple[str, ...]
    rssi_dbm: float | None
    snr_db: float | None
    notes: frozenset[str]
    code: str | None
    coverage: str

    @property
    def index(self) -> int:
        return MODES.index(self.mode)

    @property
    def source_id(self) -> str:
        return "synthetic-m3c-" + self.mode.replace("_", "-")

    @property
    def key(self) -> str:
        return public_key(self.index)

    def rounds(self, requests: int) -> int | None:
        """Convert answered requests to complete query rounds, or None during one."""
        # A companion also lists its contacts once per connection.
        size, once = (2, 1) if self.mode == "companion" else (len(CLI_QUERIES), 0)
        complete, partial = divmod(requests - once, size)
        return complete if complete >= 1 and not partial else None

    def excluded(self, rounds: int) -> dict[tuple[str, str], int]:
        """Count stored reports that are not traffic. Only repeater status repeats."""
        identity = {("local_identity", "local_report"): 1}
        if self.mode == "companion":
            return {**identity, ("contact", "device_cache"): 1}
        return {**identity, ("local_status", "local_report"): 3 * rounds}


CASES = (
    MeshCoreCase(
        "companion",
        "Fictional companion",
        ADVERTS,
        ("observe", "traffic", "signal", "contacts"),
        -91.0,
        2.0,
        frozenset(
            {
                "companion_packet_log",
                "advert_signature_verified",
                "advert_key_matches_radio_contact",
            }
        ),
        None,
        "connected",
    ),
    MeshCoreCase(
        "repeater_log",
        "Fictional repeater log",
        ADVERTS,
        ("observe", "traffic", "local_status"),
        None,
        None,
        frozenset({"repeater_packet_log", "advert_signature_verified", "signal_not_reported"}),
        None,
        "connected",
    ),
    MeshCoreCase(
        "repeater_status",
        "Fictional repeater status",
        0,
        ("observe", "local_status"),
        None,
        None,
        frozenset(),
        "status_only",
        "limited",
    ),
)
OBSERVERS = tuple(case for case in CASES if case.adverts)
MESHCORE_TRAFFIC = {case.source_id: case.adverts for case in OBSERVERS}
ACTIVE_STATES = {
    ACTIVE_MQTT: "subscribed",
    DIRECT: "connected",
    **{case.source_id: "connected" for case in CASES},
}
SOURCE_KINDS = {
    ACTIVE_MQTT: "mqtt",
    CHECK_ONLY_MQTT: "mqtt",
    DIRECT: "direct",
    **{case.source_id: "meshcore" for case in CASES},
}


@dataclass(frozen=True)
class Networks:
    meshtastic: str
    meshcore: str


def seed(
    service: SourceService, broker: BrokerFixture, radio: DirectFixture, meshcore: DirectFixture
) -> Networks:
    """Address each radio fixture by its container name, because both share one alias."""
    networks = Networks(
        service.create_network("Synthetic Meshtastic", ACTOR, uuid4().hex).id,
        service.create_network("Synthetic MeshCore", ACTOR, uuid4().hex, protocol="meshcore").id,
    )
    for case in CASES:
        service.save_meshcore_source(
            MeshCoreSettings(
                case.name,
                networks.meshcore,
                cast(MeshCoreSourceType, case.mode),
                "tcp",
                meshcore.container,
                case.key,
                port=MESHCORE_FIRST_PORT + case.index,
                enabled=True,
                operation_timeout_seconds=5,
                handshake_timeout_seconds=30,
            ),
            ACTOR,
            uuid4().hex,
            source_id=case.source_id,
        )
    service.save_direct_source(
        DirectSettings(
            "Synthetic TCP",
            networks.meshtastic,
            "tcp",
            radio.container,
            f"!{FIRST_NODE:08x}",
            port=FIRST_PORT,
            enabled=True,
            operation_timeout_seconds=5,
            handshake_timeout_seconds=30,
        ),
        ACTOR,
        uuid4().hex,
        source_id=DIRECT,
    )
    for source_id, enabled in ((ACTIVE_MQTT, True), (CHECK_ONLY_MQTT, False)):
        service.save_source(
            MqttSettings(
                "Synthetic MQTT" if enabled else "Synthetic check-only MQTT",
                networks.meshtastic,
                "broker",
                (broker.prefix + "/2/e/#",),
                port=1883,
                tls=False,
                allow_insecure=True,
                enabled=enabled,
            ),
            ("subscriber", read_secret_file(broker.directory / "subscriber.password")),
            ACTOR,
            uuid4().hex,
            source_id=source_id,
        )
    return networks


def source_health(database: Database) -> list[dict[str, Any]]:
    return [
        *health(database),
        *(
            dict(
                id=row.id,
                enabled=row.settings.enabled,
                kind="meshcore",
                source_type=row.settings.source_type,
                capabilities=row.capabilities,
                **asdict(row.health),
            )
            for row in PostgresSourceRepository(database).meshcore_sources()
        ),
    ]


def active_states(sources: list[dict[str, Any]]) -> dict[str, str]:
    return {row["id"]: row["state"] for row in sources if row["enabled"]}


def meshcore_history(database: Database) -> list[ObservationHistoryRow]:
    with database.session() as session:
        return list(
            session.scalars(
                select(ObservationHistoryRow)
                .where(ObservationHistoryRow.protocol == "meshcore")
                .order_by(ObservationHistoryRow.received_at, ObservationHistoryRow.receipt_id)
            )
        )


def node_identities(database: Database) -> list[NodeIdentityRow]:
    with database.session() as session:
        return list(session.scalars(select(NodeIdentityRow).order_by(NodeIdentityRow.id)))


def meshcore_traffic(rows: list[ObservationHistoryRow]) -> dict[str, int]:
    return dict(Counter(row.source_id for row in rows if row.counts_as_traffic))


def excluded_reports(rows: list[ObservationHistoryRow]) -> dict[str, dict[tuple[str, str], int]]:
    return {
        case.source_id: dict(
            Counter(
                (row.payload["packet_type"], row.payload["ingest_class"])
                for row in rows
                if row.source_id == case.source_id and not row.counts_as_traffic
            )
        )
        for case in CASES
    }


def history_checks(rows: list[ObservationHistoryRow], rounds: dict[str, int]) -> dict[str, bool]:
    live = [row for row in rows if row.counts_as_traffic]
    cases = {case.source_id: case for case in CASES}
    return {
        "meshcore_receptions_by_source": meshcore_traffic(rows) == MESHCORE_TRAFFIC,
        "meshcore_logical_packets": len({row.logical_id for row in live}) == ADVERTS,
        "status_and_contacts_excluded": excluded_reports(rows)
        == {case.source_id: case.excluded(rounds[case.source_id]) for case in CASES},
        "no_integer_ids": all(row.native_sender is None and row.packet_id == 0 for row in rows),
        "verified_advert_receptions": all(
            row.native_key == ADVERT_KEY
            and row.payload["packet_type"] == "advert"
            and row.payload["ingest_class"] == "live"
            and row.payload["authenticity"] == "public_key_verified"
            and row.payload["gateway_key"] == cases[row.source_id].key
            for row in live
        ),
        "signal_per_mode": all(
            (row.payload["rssi_dbm"], row.payload["snr_db"])
            == (cases[row.source_id].rssi_dbm, cases[row.source_id].snr_db)
            for row in live
        ),
        "reception_notes_per_mode": all(
            frozenset(row.notes) == cases[row.source_id].notes for row in live
        ),
    }


def identity_checks(identities: list[NodeIdentityRow], networks: Networks) -> dict[str, bool]:
    expected = {
        meshcore_node_id(networks.meshcore, key): (networks.meshcore, None, key, state)
        for key, state in (
            (ADVERT_KEY, "public_key_verified"),
            *((case.key, "unverified") for case in CASES),
        )
    }
    stored = {
        row.id: (row.network_id, row.native_id, row.native_key, row.identity_state)
        for row in identities
        if row.protocol == "meshcore"
    }
    sender = meshcore_node_id(networks.meshcore, ADVERT_KEY)
    notes = next((set(row.notes) for row in identities if row.id == sender), set[str]())
    return {
        "full_key_identities": stored == expected,
        "verified_sender_notes": "advert_signature_verified" in notes
        and "identity_claim_unverified" not in notes,
        "protocol_identities_stay_separate": all(
            row.network_id == networks.meshtastic and row.native_key is None
            for row in identities
            if row.protocol != "meshcore"
        ),
    }


def workspace_checks(
    workspace: Workspace, filtered: Workspace, networks: Networks, excluded: int
) -> dict[str, bool]:
    sender = meshcore_node_id(networks.meshcore, ADVERT_KEY)
    radios = {case.source_id: meshcore_node_id(networks.meshcore, case.key) for case in CASES}
    nodes = [row for row in workspace.nodes if row.protocol == "meshcore"]
    packets = [
        row for row in workspace.traffic if row.protocol == "meshcore" and row.counts_as_traffic
    ]
    sources = {row.id: row for row in workspace.sources}
    # Time after the last report is unknown, so compare the newest recorded interval.
    coverage = {row.source_id: row.state for row in workspace.coverage if row.state != "unknown"}
    signals = {
        (case.source_id, radios[case.source_id], case.rssi_dbm, case.snr_db) for case in OBSERVERS
    }
    links = {
        (
            case.source_id,
            sender,
            radios[case.source_id],
            "local_reception",
            case.snr_db,
            ADVERTS,
            ADVERTS if case.snr_db is not None else 0,
        )
        for case in OBSERVERS
    }
    logical = MQTT_PACKETS + DIRECT_LIVE + ADVERTS
    receptions = MQTT_PACKETS + DIRECT_LIVE + sum(MESHCORE_TRAFFIC.values())
    statistics = workspace.statistics
    return {
        "shared_workspace_protocols": workspace.options.protocols == ("meshcore", "meshtastic")
        and not workspace.fixture,
        "workspace_sources": {id: row.protocol for id, row in sources.items()}
        == {
            id: "meshcore" if kind == "meshcore" else "meshtastic"
            for id, kind in SOURCE_KINDS.items()
        },
        "workspace_totals": (
            statistics.logical_packets,
            statistics.receptions,
            statistics.excluded_observations,
        )
        == (logical, receptions, excluded),
        "meshcore_filter_totals": (
            filtered.statistics.logical_packets,
            filtered.statistics.receptions,
        )
        == (ADVERTS, sum(MESHCORE_TRAFFIC.values())),
        "shared_packets_keep_both_receptions": len(packets) == ADVERTS
        and all(
            packet.reception_count == packet.observation_count == len(OBSERVERS)
            and {
                (row.source_id, row.receiver, row.rssi_dbm, row.snr_db) for row in packet.receptions
            }
            == signals
            for packet in packets
        ),
        "verified_packet_sender": all(
            packet.sender == sender
            and packet.packet_id is None
            and packet.packet_type == "advert"
            and packet.provenance.startswith(VERIFIED_BASIS)
            for packet in packets
        ),
        "links_keep_known_signal_only": {
            (
                row.source_id,
                row.transmitter,
                row.receiver,
                row.evidence,
                row.snr_db,
                row.sample_count,
                row.known_signal_samples,
            )
            for row in workspace.links
            if row.source_id in radios
        }
        == links,
        # A contact or status report must never make a node look heard.
        "only_the_sender_was_heard": {row.id: row.last_heard is not None for row in nodes}
        == {sender: True, **dict.fromkeys(radios.values(), False)},
        "node_names": {row.id: row.name for row in nodes}
        == {sender: ADVERT_NAME, **{radios[case.source_id]: case.name for case in CASES}},
        "capabilities_per_mode": {
            id: row.capabilities for id, row in sources.items() if id in radios
        }
        == {case.source_id: case.capabilities for case in CASES},
        "coverage_per_mode": {id: coverage.get(id) for id in ACTIVE_STATES}
        == {
            ACTIVE_MQTT: "connected",
            DIRECT: "connected",
            **{case.source_id: case.coverage for case in CASES},
        },
        "no_recorded_loss_interval": not any(row.dropped_count for row in workspace.coverage),
    }


def health_checks(sources: list[dict[str, Any]], receipts: dict[str, int]) -> dict[str, bool]:
    active = [row for row in sources if row["enabled"]]
    meshcore = {row["id"]: row for row in active if row["kind"] == "meshcore"}
    return {
        "source_kinds": {row["id"]: row["kind"] for row in sources} == SOURCE_KINDS,
        "source_states": active_states(sources) == ACTIVE_STATES,
        "no_loss_or_reconnect": not any(
            row[name] for row in active for name in ("dropped", "recorded_loss", "reconnects")
        ),
        "no_invalid_meshcore_records": not any(row["invalid"] for row in meshcore.values()),
        "source_codes": {id: row["code"] for id, row in meshcore.items()}
        == {case.source_id: case.code for case in CASES},
        "verified_radio_keys": {id: row["radio_node_id"] for id, row in meshcore.items()}
        == {case.source_id: "meshcore:" + case.key for case in CASES},
        "periodic_probe_reported": all(
            row["probe_duration_seconds"] is not None for row in meshcore.values()
        ),
        "reported_receipts": all(
            row["received"] == row["decoded"] == receipts.get(id) for id, row in meshcore.items()
        ),
    }


def storage_checks(
    stored: dict[str, Any], generations: dict[str, int], receipts: dict[str, int], excluded: int
) -> dict[str, bool]:
    total = sum(receipts.values())
    return {
        "receipts_by_source": stored["per_source"] == receipts,
        "all_receipts_projected": stored["receipts"]
        == stored["projected_receipts"]
        == stored["receptions"]
        == total,
        "excluded_receptions": stored["excluded_receptions"] == excluded,
        "stable_generations": stored["generations"]
        == generations
        == {**dict.fromkeys(ACTIVE_STATES, 1), CHECK_ONLY_MQTT: 0},
    }


@dataclass
class Trial:
    stack: Stack
    database: Database
    broker: BrokerFixture
    radio: DirectFixture
    meshcore: DirectFixture
    report: dict[str, Any]
    started: float = field(default_factory=time.monotonic)
    collectors: set[int] = field(default_factory=set[int])

    def elapsed(self) -> float:
        return round(time.monotonic() - self.started, 3)

    def capture(self, stage: str) -> dict[str, Any]:
        snapshot: dict[str, Any] = dict(
            stage=stage, elapsed_seconds=self.elapsed(), **probe(self.stack)
        )
        self.report["observations"].append(snapshot)
        self.report["final_probe"] = snapshot
        if any(snapshot["memory_events"].get(key, 0) for key in ("oom", "oom_kill")):
            raise TrialError("The connector cgroup recorded memory exhaustion")
        if not self.collectors <= children(snapshot):
            raise TrialError("A collector process was replaced")
        return snapshot

    def wait(
        self, stage: str, seconds: float, interval: float, ready: Callable[[dict[str, Any]], bool]
    ) -> dict[str, Any]:
        """Poll one condition, sampling the connector cgroup on every pass."""
        self.report["stage"] = stage
        began = time.monotonic()
        while True:
            snapshot = self.capture(stage)
            if ready(snapshot):
                self.report["timings"][stage] = round(time.monotonic() - began, 3)
                return snapshot
            if time.monotonic() - began >= seconds:
                raise TrialError(f"Stage {stage} did not finish within {seconds:g} seconds")
            time.sleep(interval)

    def radio_stats(self) -> RadioStats:
        return cast(RadioStats, self.meshcore.status()["radios"])

    def rounds(self, stats: RadioStats) -> dict[str, int] | None:
        """Return complete query rounds per source, or None while any is in progress."""
        result: dict[str, int] = {}
        for case in CASES:
            complete = case.rounds(stats[case.mode]["requests"])
            if complete is None:
                return None
            result[case.source_id] = complete
        return result

    def observe(self, seconds: int) -> None:
        """Cover a periodic probe, and stop at once if a local query adds traffic."""
        self.report["stage"] = "periodic_probe_observation"
        timeline: list[dict[str, Any]] = []
        self.report["traffic_timeline"] = timeline
        began = time.monotonic()
        while True:
            self.capture("periodic_probe_observation")
            rows, stats = meshcore_history(self.database), self.radio_stats()
            traffic = meshcore_traffic(rows)
            timeline.append(
                dict(
                    elapsed_seconds=self.elapsed(),
                    counted_receptions=traffic,
                    stored_records=len(rows),
                    requests={mode: stats[mode]["requests"] for mode in MODES},
                )
            )
            if traffic != MESHCORE_TRAFFIC:
                raise TrialError("Counted MeshCore traffic changed without a new RF frame")
            remaining = seconds - (time.monotonic() - began)
            if remaining <= 0:
                break
            time.sleep(min(5, remaining))
        self.report["timings"]["periodic_probe_observation"] = round(time.monotonic() - began, 3)

    def check_mqtt(self, service: SourceService) -> None:
        requests = [
            service.enqueue_check(source_id, ACTOR, uuid4().hex)
            for source_id in (ACTIVE_MQTT, CHECK_ONLY_MQTT)
        ]
        observed_children: list[int] = []

        def finished(snapshot: dict[str, Any]) -> bool:
            observed_children.append(len(children(snapshot)))
            self.report["maximum_simultaneous_children"] = max(observed_children)
            results = [asdict(service.check(row.id)) for row in requests]
            self.report["mqtt_checks"] = results
            return all(row["state"] != "queued" for row in results)

        self.wait("overlapping_mqtt_checks", 60, 0.25, finished)
        if any(row["state"] != "succeeded" for row in self.report["mqtt_checks"]):
            raise TrialError("A saved MQTT check did not succeed")
        if max(observed_children, default=0) != ACTIVE_COLLECTORS + CONCURRENT_CHECKS:
            raise TrialError("Five collectors and two checks were not observed together")

    def evaluate(
        self,
        snapshot: dict[str, Any],
        networks: Networks,
        baseline: dict[str, int],
        generations: dict[str, int],
    ) -> bool:
        """Record every named check. A probe in progress is retried, never excused."""
        stats = self.radio_stats()
        rounds = self.rounds(stats)
        stored = counts(self.database)
        rows, sources = meshcore_history(self.database), source_health(self.database)
        repository = PostgresObservationRepository(self.database)
        workspace = repository.read_workspace(WorkspaceQuery(use_default_range=True))
        filtered = repository.read_workspace(
            WorkspaceQuery(WorkspaceFilters(protocol="meshcore"), use_default_range=True)
        )
        _, metadata = container(self.stack)
        direct = cast(RadioStats, self.radio.status()["radios"])["0"]
        settled = rounds is not None and stats == self.radio_stats()
        complete = rounds or baseline
        reports = {
            case.source_id: sum(case.excluded(complete[case.source_id]).values()) for case in CASES
        }
        excluded = DIRECT_CACHED + sum(reports.values())
        receipts = {
            ACTIVE_MQTT: MQTT_PACKETS,
            DIRECT: DIRECT_LIVE + DIRECT_CACHED,
            **{case.source_id: case.adverts + reports[case.source_id] for case in CASES},
        }
        checks = {
            "fixture_queries_settled": settled,
            "local_queries_repeated": all(complete[id] > baseline[id] for id in baseline),
            "one_connection_per_radio": all(stats[mode]["connections"] == 1 for mode in MODES)
            and direct["connections"] == 1,
            "no_unsafe_requests": not any(stats[mode]["unsafe_requests"] for mode in MODES)
            and direct["unsafe_requests"] == 0,
            "raw_frames": {case.mode: stats[case.mode]["raw_frames"] for case in CASES}
            == {case.mode: case.adverts for case in CASES},
            "same_collector_processes": children(snapshot) == self.collectors,
            "container_not_restarted": metadata["RestartCount"] == 0
            and metadata["State"]["Running"]
            and not metadata["State"]["OOMKilled"],
            **storage_checks(stored, generations, receipts, excluded),
            **history_checks(rows, complete),
            **identity_checks(node_identities(self.database), networks),
            **workspace_checks(workspace, filtered, networks, excluded),
            **health_checks(sources, receipts),
        }
        self.report.update(
            evidence_checks=checks,
            failed_checks=sorted(name for name, passed in checks.items() if not passed),
            query_rounds=dict(baseline=baseline, final=rounds),
            expected=dict(receipts=receipts, excluded_receptions=excluded),
            workspace_statistics=asdict(workspace.statistics),
            meshcore_receptions=[
                dict(
                    source_id=row.source_id,
                    logical_id=row.logical_id,
                    sender_key=row.native_key,
                    rssi_dbm=row.payload["rssi_dbm"],
                    snr_db=row.payload["snr_db"],
                    notes=row.notes,
                )
                for row in rows
                if row.counts_as_traffic
            ],
            meshcore_excluded={
                source_id: {"/".join(kind): count for kind, count in kinds.items()}
                for source_id, kinds in excluded_reports(rows).items()
            },
        )
        return all(checks.values())

    def measure(self, observe_seconds: int) -> None:
        self.capture("before_sources")
        service = service_for(self.database, self.stack)
        networks = seed(service, self.broker, self.radio, self.meshcore)

        connected = self.wait(
            "source_startup",
            90,
            1,
            lambda _: active_states(source_health(self.database)) == ACTIVE_STATES,
        )
        if len(children(connected)) != ACTIVE_COLLECTORS:
            raise TrialError("Healthy sources must have exactly five collector processes")
        self.collectors = children(connected)

        baseline: dict[str, int] = {}

        def collected(_: dict[str, Any]) -> bool:
            stats = self.radio_stats()
            if (rounds := self.rounds(stats)) is None:
                return False
            baseline.update(rounds)
            return (
                all(stats[case.mode]["raw_frames"] == case.adverts for case in CASES)
                and meshcore_traffic(meshcore_history(self.database)) == MESHCORE_TRAFFIC
            )

        self.wait("initial_meshcore_adverts", 30, 0.5, collected)
        generations: dict[str, int] = counts(self.database)["generations"]
        self.report.update(
            original_collector_pids=sorted(self.collectors), original_generations=generations
        )

        asyncio.run(publish(self.broker))
        self.observe(observe_seconds)
        self.check_mqtt(service)
        self.wait(
            "final_evidence",
            40,
            1,
            lambda snapshot: self.evaluate(snapshot, networks, baseline, generations),
        )

    def diagnose(self) -> None:
        """Keep the final state of a passing or failed run before its removal."""
        collect: dict[str, Callable[[], object]] = {
            "counts": lambda: counts(self.database),
            "source_health": lambda: source_health(self.database),
            "meshcore_fixture": self.meshcore.status,
            "direct_fixture": self.radio.status,
            "container_state": lambda: container_state(self.stack),
        }
        for name, read in collect.items():
            with suppress(Exception):
                self.report[name] = read()


def container_state(stack: Stack) -> dict[str, Any]:
    _, metadata = container(stack)
    return dict(
        restart_count=metadata["RestartCount"],
        **{key: metadata["State"][key] for key in ("Running", "OOMKilled", "ExitCode")},
    )


@contextmanager
def joined_networks(
    stack: Stack, broker: BrokerFixture, radio: DirectFixture, meshcore: DirectFixture
) -> Generator[None]:
    """Join only networks whose ownership labels match this run's fixtures."""
    identifier, _ = container(stack)
    meshcore.owned("network", meshcore.network)
    networks = attach(stack, broker, radio)
    try:
        docker("network", "connect", meshcore.network, identifier)
        networks.append(meshcore.network)
        yield
    finally:
        for network in networks:
            # Removing the connector container later also releases a failed detach.
            with suppress(HarnessError, subprocess.SubprocessError):
                docker("network", "disconnect", network, identifier)


def run(
    stack: Stack,
    fixtures: dict[str, Fixture],
    observe_seconds: int,
    report: dict[str, Any],
    *,
    before_files: dict[str, str] | None = None,
    changed_during_run: set[str] | None = None,
) -> None:
    began = time.monotonic()
    stack.up(build=True)
    if before_files is not None:
        after_build_files, after_build_manifest = collect_provenance()
        build_changes = diff_file_maps(before_files, after_build_files)
        if build_changes:
            if changed_during_run is not None:
                changed_during_run.update(build_changes)
            provenance = cast(dict[str, Any], report["method"]["provenance"])
            provenance["after_build"] = after_build_manifest
            provenance["unchanged"] = False
            provenance["changed_paths"] = sorted(build_changes)
            raise TrialError("Measurement inputs changed during image build")
    stack.database_up()
    _, metadata = container(stack)
    image: str = metadata["Image"]
    report["image_id"] = image
    report["connector_limits"] = {
        key: metadata["HostConfig"][key]
        for key in ("Memory", "MemorySwap", "NanoCpus", "PidsLimit")
    }
    report["timings"]["stack_startup"] = round(time.monotonic() - began, 3)
    report["stage"] = "fixture_startup"
    database = database_for(stack)
    try:
        report["starting_fixture"] = "broker"
        with owned_broker() as broker:
            fixtures["broker"] = broker
            report["starting_fixture"] = "meshtastic_radio"
            with owned_radios(image, radio_count=1) as radio:
                fixtures["meshtastic_radio"] = radio
                report["starting_fixture"] = "meshcore_radios"
                with owned_meshcore_radios(image) as meshcore:
                    fixtures["meshcore_radios"] = meshcore
                    report["starting_fixture"] = None
                    with joined_networks(stack, broker, radio, meshcore):
                        trial = Trial(stack, database, broker, radio, meshcore, report)
                        try:
                            trial.measure(observe_seconds)
                        finally:
                            trial.diagnose()
    finally:
        database.dispose()


def owned_resources(stack: Stack, fixtures: dict[str, Fixture]) -> dict[str, dict[str, int]]:
    return {
        "app": {
            **remaining_resources(stack.project, "com.docker.compose.project"),
            "image": len(docker("image", "ls", "--quiet", stack.image_tags[0]).split()),
        },
        **{
            name: remaining_resources(fixture.project, "org.bunnyui.owner")
            for name, fixture in fixtures.items()
        },
    }


def clean_up(stack: Stack, fixtures: dict[str, Fixture]) -> dict[str, Any]:
    """Attempt every owned removal, then repeat once for resources that were in use."""
    steps: dict[str, Callable[[], None]] = {
        "app": lambda: load(stack.directory).down(volumes=True),
        **{name: fixture.down for name, fixture in fixtures.items()},
    }
    result: dict[str, Any] = dict(complete=False)
    for _ in range(2):
        failures: list[str] = []
        for name, step in steps.items():
            try:
                step()
            except Exception:
                failures.append(name)
        result["failed_steps"] = failures
        try:
            remaining = owned_resources(stack, fixtures)
        except Exception:
            failures.append("inspection")
            continue
        result["remaining_resources"] = remaining
        if not failures and not any(sum(kinds.values()) for kinds in remaining.values()):
            result["complete"] = True
            break
    return result


def resolve_output(output: Path | None, *, root: Path | None = None) -> Path:
    if output is not None:
        return output
    base = ROOT if root is None else root
    return base / DEFAULT_OUTPUT_RELATIVE


def provenance_manifest(root: Path | None = None) -> ProvenanceManifest:
    """Hash the inputs under the current ROOT unless another root is given."""
    return collect_manifest(ROOT if root is None else root)


def collect_provenance(root: Path | None = None) -> tuple[dict[str, str], ProvenanceManifest]:
    manifest = provenance_manifest(root)
    return dict(manifest["files"]), manifest


def file_hashes(root: Path | None = None) -> dict[str, str]:
    """Return a flat summary of manifest, key file, and group SHA-256 digests."""
    return summary_hashes(provenance_manifest(root))


def reproduce_command(observe_seconds: int, output: Path, *, root: Path | None = None) -> str:
    command = (
        "uv run --locked python scripts/measure_meshcore_sources.py "
        f"--observe-seconds {observe_seconds}"
    )
    base = (ROOT if root is None else root).resolve()
    try:
        relative = output.resolve().relative_to(base)
    except ValueError:
        return command
    if is_excluded(relative.as_posix()):
        return command
    return f"{command} --output {relative.as_posix()}"


def saved_runs(output: Path | None = None) -> list[dict[str, Any]]:
    path = resolve_output(output)
    if path.is_symlink():
        raise HarnessError("The measurement output path cannot be a symbolic link")
    if path.parent.exists() and not path.parent.is_dir():
        raise HarnessError("The measurement output parent must be a directory")
    if not path.exists():
        return []
    if not path.is_file():
        raise HarnessError("The measurement output path must be a regular file")
    try:
        raw: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise HarnessError("The saved measurement report is not valid JSON") from error
    if not isinstance(raw, dict):
        raise HarnessError("The saved measurement report has an unexpected layout")
    data = cast(dict[str, object], raw)
    if set(data) != {"runs"} or not isinstance(data["runs"], list):
        raise HarnessError("The saved measurement report has an unexpected layout")
    runs = cast(list[object], data["runs"])
    if not all(isinstance(entry, dict) for entry in runs):
        raise HarnessError("The saved measurement report has an unexpected layout")
    return cast(list[dict[str, Any]], runs)


def append_run(output: Path, report: dict[str, Any]) -> None:
    runs = saved_runs(output)
    payload = (
        json.dumps(
            {"runs": [*runs, report]},
            indent=2,
            default=lambda value: value.isoformat(),
        )
        + "\n"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    mode = output.stat().st_mode & 0o777 if output.exists() else None
    descriptor, temporary = tempfile.mkstemp(prefix=f".{output.name}.", dir=output.parent)
    temporary_path = Path(temporary)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(payload)
        if mode is not None:
            os.chmod(temporary_path, mode)
        os.replace(temporary_path, output)
    finally:
        temporary_path.unlink(missing_ok=True)


def new_report(
    observe_seconds: int,
    output: Path | None = None,
    before_manifest: ProvenanceManifest | None = None,
) -> dict[str, Any]:
    manifest = provenance_manifest() if before_manifest is None else before_manifest
    selected_output = resolve_output(output)
    return dict(
        status="failed",
        stage="stack_startup",
        started_at=datetime.now(UTC).isoformat(),
        host=dict(
            architecture=platform.machine(),
            kernel=platform.release(),
            cpu_count=os.cpu_count(),
            python=platform.python_version(),
        ),
        active_collectors=dict(
            mqtt=1, direct_tcp=1, **{"meshcore_" + case.mode: 1 for case in CASES}
        ),
        concurrent_checks=CONCURRENT_CHECKS,
        starting_fixture=None,
        timings=dict[str, float](),
        observations=list[dict[str, Any]](),
        method=dict(
            reproduce=reproduce_command(observe_seconds, selected_output),
            fixture_only=True,
            observation_only=True,
            sha256=summary_hashes(manifest),
            provenance=dict(
                before=manifest,
                after=None,
                unchanged=None,
                changed_paths=list[str](),
            ),
            memory_scope=(
                "Connector cgroup with its supervisor, children, health checks, and read-only "
                "probes. Broker, radio, database, app, and worker containers are excluded."
            ),
            limitations=[
                "One bounded synthetic trial, not sustained throughput or maximum capacity.",
                "All radios are fictional TCP servers. No serial, Bluetooth, firmware, or RF "
                "behavior is accepted here.",
                "MeshCore traffic is five signed adverts, sent once to each traffic observer.",
                "Path, encrypted, malformed, and unsigned MeshCore packets are not exercised.",
                "Reconnection, contention, and radio failure need their own tests.",
                "The companion reports one contact, and each repeater reports fixed counters.",
                "Saved checks use two MQTT rows. The disabled row must never start a collector.",
                "Cgroup peak includes cache and measurement overhead and is not reset.",
            ],
        ),
    )


def resource_summary(final: dict[str, Any]) -> dict[str, Any]:
    return dict(
        memory_limit_bytes=final["memory_max"],
        memory_peak_bytes=final["memory_peak"],
        memory_headroom_bytes=final["memory_max"] - final["memory_peak"],
        swap_current_bytes=final["memory_swap_current"],
        swap_limit_bytes=final["memory_swap_max"],
        memory_events=final["memory_events"],
        cpu_max=final["cpu_max"],
        pids_max=final["pids_max"],
    )


def interrupt(_signum: int, _frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-seconds", type=int, default=75)
    parser.add_argument(
        "--output",
        type=Path,
        default=None,
        help="Append JSON evidence to this path (defaults under .cache/bunny-ui).",
    )
    arguments = parser.parse_args(argv)
    if not 65 <= arguments.observe_seconds <= 90:
        parser.error("--observe-seconds must be between 65 and 90 to cover a periodic probe")
    return arguments


def _finalize_provenance(
    report: dict[str, Any],
    before_files: dict[str, str],
    changed_during_run: set[str],
) -> bool:
    after_files, after_manifest = collect_provenance()
    all_changes = sorted(changed_during_run | diff_file_maps(before_files, after_files))
    unchanged = not all_changes
    provenance = cast(dict[str, Any], report["method"]["provenance"])
    provenance.update(after=after_manifest, unchanged=unchanged, changed_paths=all_changes)
    if "evidence_checks" in report:
        checks = cast(dict[str, bool], report["evidence_checks"])
        checks["inputs_unchanged"] = unchanged
        report["failed_checks"] = sorted(name for name, passed in checks.items() if not passed)
    return unchanged


def main(argv: Sequence[str] | None = None) -> int:
    arguments = parse_args(argv)
    observe_seconds: int = arguments.observe_seconds
    output = resolve_output(cast(Path | None, arguments.output))
    # Reject a damaged or non-report output file before creating anything.
    saved_runs(output)
    before_files, before_manifest = collect_provenance()
    report = new_report(observe_seconds, output, before_manifest)
    provenance = cast(dict[str, Any], report["method"]["provenance"])
    changed_during_run: set[str] = set()
    began = time.monotonic()
    stack = initialize(test=True, app_port=None, fixture_mode=False)
    fixtures: dict[str, Fixture] = {}
    cleanup: dict[str, Any] = {"complete": False}
    previous_signals = {
        signum: signal.getsignal(signum) for signum in (signal.SIGINT, signal.SIGTERM)
    }
    signal.signal(signal.SIGTERM, interrupt)
    try:
        run(
            stack,
            fixtures,
            observe_seconds,
            report,
            before_files=before_files,
            changed_during_run=changed_during_run,
        )
        if not _finalize_provenance(report, before_files, changed_during_run):
            raise TrialError("Measurement inputs changed during the trial")
        report["status"], report["stage"] = "passed", "complete"
    except KeyboardInterrupt:
        report["failure"] = "interrupted"
    except (TrialError, ProvenanceError) as error:
        report["failure"] = str(error)
    except Exception as error:
        # Other messages can name private files, so keep only the type.
        report["failure"] = "Unexpected " + type(error).__name__
    finally:
        try:
            # Removal is bounded by the helpers, so another signal must not stop it.
            for signum in (signal.SIGINT, signal.SIGTERM):
                signal.signal(signum, signal.SIG_IGN)
            cleanup = clean_up(stack, fixtures)
            # A fixture that failed to start removes itself, but it never exposed the
            # project name that would let this run verify the removal.
            if report["starting_fixture"] is not None:
                cleanup.update(complete=False, unverified_fixture=report["starting_fixture"])
            report["cleanup"] = cleanup
            if not cleanup["complete"]:
                report["status"] = "failed"
                report.setdefault("failure", "Owned resource removal was not confirmed")
            if provenance["after"] is None:
                with suppress(Exception):
                    _finalize_provenance(report, before_files, changed_during_run)
            if provenance["unchanged"] is not True:
                report["status"] = "failed"
                report.setdefault("failure", "Measurement inputs changed during the trial")
            if "final_probe" in report:
                report["resource_summary"] = resource_summary(report["final_probe"])
            report["timings"]["total"] = round(time.monotonic() - began, 3)
            append_run(output, report)
        finally:
            for signum, handler in previous_signals.items():
                signal.signal(signum, handler)
    removal = "confirmed" if cleanup["complete"] else "not confirmed"
    print(f"Synthetic MeshCore measurement {report['status']}; resource removal {removal}.")
    if report["status"] != "passed":
        print(f"Stage: {report['stage']}. Reason: {report['failure']}.")
        if report.get("failed_checks"):
            print("Failed checks: " + ", ".join(report["failed_checks"]))
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ProvenanceError as error:
        print(f"Synthetic MeshCore measurement failed. Reason: {error}.", file=sys.stderr)
        raise SystemExit(1) from None
    except Exception:
        print("Synthetic MeshCore measurement failed.", file=sys.stderr)
        raise SystemExit(1) from None
