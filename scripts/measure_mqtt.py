"""Measure fictional MQTT decode/storage and a 1,000-receipt worker backlog.

Run with the repository Python environment and BUNNY_UI_TEST_DATABASE_CONFIG,
under the shared heavy-command lock. No broker, radio, or production service is
contacted. Each scenario migrates a unique schema and drops it even on failure.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.metadata
import json
import os
import platform
import sys
from collections import Counter
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from statistics import median
from threading import Event, Timer
from time import perf_counter
from typing import Any
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend/src"))
sys.path.insert(0, str(ROOT / "plugins/meshtastic_mqtt"))
sys.path.insert(0, str(ROOT / "plugins/meshtastic"))
sys.path.insert(0, str(ROOT / "plugins/fixture"))

from bunnyui.domain.ingestion import BrokerMessage, ChannelKey, IngestionDelivery  # noqa: E402
from bunnyui.domain.sources import MqttSettings  # noqa: E402
from bunnyui.domain.workspace import TimeRange, WorkspaceQuery  # noqa: E402
from bunnyui.runtime.roles import run_worker  # noqa: E402
from bunnyui.services.sources import SourceService  # noqa: E402
from bunnyui.storage.database import Database  # noqa: E402
from bunnyui.storage.ingestion import PostgresIngestionRepository  # noqa: E402
from bunnyui.storage.migrations import migrate  # noqa: E402
from bunnyui.storage.observations import PostgresObservationRepository  # noqa: E402
from bunnyui.storage.projector import Projector  # noqa: E402
from bunnyui.storage.source_runtime import RuntimeSource, SourceRuntimeRepository  # noqa: E402
from bunnyui.storage.sources import PostgresSourceRepository  # noqa: E402
from bunnyui_meshtastic_mqtt import decode  # noqa: E402
from bunnyui_meshtastic_mqtt.generated.meshtastic import (  # noqa: E402
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
    telemetry_pb2,
)
from sqlalchemy import text  # noqa: E402
from sqlalchemy.engine import URL  # noqa: E402

REFERENCE = datetime(2026, 12, 23, 12, tzinfo=UTC)
OUTPUT = ROOT / "docs/implementation/2026-12-23-mqtt-measurements.json"
INGEST_TABLES = {
    "ingestion_receipt",
    "observation_history",
    "logical_packet",
    "packet_key",
    "committed_work",
    "packet_fact",
    "reception_fact",
    "link_fact",
    "telemetry_fact",
    "evidence_state",
    "cached_receipt",
    "cached_snapshot",
    "position_candidate",
    "rollup_bucket",
    "rollup_reception",
    "rollup_signal",
    "rollup_packet",
    "rollup_active_node",
    "rollup_telemetry",
    "rollup_coverage",
    "rollup_suppressed_reception",
    "rollup_suppressed_signal",
    "rollup_suppressed_telemetry",
    "maintenance_state",
    "maintenance_task",
    "partition_retirement",
    "node_metadata_baseline",
    "storage_policy",
    "storage_pressure",
    "storage_transition",
    "storage_sample",
}


@dataclass(frozen=True)
class Sample:
    kind: str
    message: BrokerMessage
    keys: tuple[ChannelKey, ...] = ()


def envelope(
    packet: mesh_pb2.MeshPacket, index: int, *, retained: bool = False, is_map: bool = False
) -> BrokerMessage:
    gateway = f"!{0xAABBCCDD + index % 2:08x}"
    body = mqtt_pb2.ServiceEnvelope(packet=packet, channel_id="Synthetic", gateway_id=gateway)
    return BrokerMessage(
        "synthetic/US/2/map/" if is_map else f"synthetic/US/2/e/Synthetic/{gateway}",
        body.SerializeToString(),
        REFERENCE + timedelta(seconds=index),
        retained,
    )


def packet(
    index: int, packet_id: int, port: portnums_pb2.PortNum, payload: bytes
) -> mesh_pb2.MeshPacket:
    result = mesh_pb2.MeshPacket(
        to=0xFFFFFFFF,
        id=packet_id,
        hop_start=3,
        hop_limit=3,
        rx_snr=7.5,
        rx_rssi=-100,
    )
    setattr(result, "from", 0x12340000 + index % 50)
    result.decoded.portnum = port
    result.decoded.payload = payload
    return result


def samples() -> tuple[Sample, ...]:
    """Fixed cardinality and timestamps; no encryption or operational inputs."""
    vector = json.loads((ROOT / "plugins/meshtastic_mqtt/fixtures/openssl-ctr.json").read_text())
    key = ChannelKey(vector["channel"], bytes.fromhex(vector["key_hex"]), "openssl-fixture")
    channel_hash = 0
    for byte in key.name.encode() + key.key:
        channel_hash ^= byte
    result: list[Sample] = []
    for index in range(100):
        value = mesh_pb2.MeshPacket(
            to=vector["destination"],
            id=vector["packet_id"],
            channel=channel_hash,
            encrypted=bytes.fromhex(vector["ciphertext_hex"]),
            hop_start=3,
            hop_limit=3,
        )
        setattr(value, "from", vector["sender"])
        result.append(Sample("known_key", envelope(value, index), (key,)))
    position_packets: list[mesh_pb2.MeshPacket] = []
    for kind, count, base in (
        ("node_info", 150, 1000),
        ("position", 150, 2000),
        ("telemetry", 150, 3000),
        ("neighbor_info", 100, 4000),
        ("opaque", 150, 5000),
        ("retained", 100, 6000),
        ("map_report", 50, 7000),
    ):
        for offset in range(count):
            sender = 0x12340000 + offset % 50
            port = portnums_pb2.NODEINFO_APP
            if kind == "node_info":
                payload = mesh_pb2.User(
                    id=f"!{sender:08x}",
                    long_name=f"Fictional measurement {offset % 50:02}",
                    short_name=f"M{offset % 50:02}",
                ).SerializeToString()
            elif kind in {"position", "retained"}:
                port = portnums_pb2.POSITION_APP
                payload = mesh_pb2.Position(
                    latitude_i=100000000 + offset % 50 * 10000,
                    longitude_i=200000000 + offset % 50 * 10000,
                    precision_bits=24,
                    time=int(REFERENCE.timestamp()),
                ).SerializeToString()
            elif kind == "telemetry":
                port = portnums_pb2.TELEMETRY_APP
                payload = telemetry_pb2.Telemetry(
                    device_metrics=telemetry_pb2.DeviceMetrics(
                        battery_level=50 + offset % 50,
                        voltage=3.7,
                        channel_utilization=2.5,
                        uptime_seconds=1000 + offset,
                    )
                ).SerializeToString()
            elif kind == "neighbor_info":
                port = portnums_pb2.NEIGHBORINFO_APP
                payload = mesh_pb2.NeighborInfo(
                    node_id=sender,
                    node_broadcast_interval_secs=21600,
                    neighbors=[
                        mesh_pb2.Neighbor(node_id=0x12340000 + (offset + 1) % 50, snr=7.5),
                        mesh_pb2.Neighbor(node_id=0x12340000 + (offset + 2) % 50, snr=-2),
                    ],
                ).SerializeToString()
            elif kind == "map_report":
                port = portnums_pb2.MAP_REPORT_APP
                payload = mqtt_pb2.MapReport(
                    long_name=f"Fictional map {offset:02}",
                    short_name=f"M{offset:02}",
                    firmware_version="2.8.synthetic",
                    latitude_i=100007936,
                    longitude_i=200015872,
                    position_precision=15,
                    has_opted_report_location=True,
                ).SerializeToString()
            else:
                payload = b""
            value = packet(offset, base + offset, port, payload)
            if kind == "opaque":
                # Authored opaque bytes are never supplied to configured-key decoding.
                value.encrypted = bytes(range(24))
            elif kind == "position":
                position_packets.append(value)
            elif kind == "retained" and offset < 50:
                value.CopyFrom(position_packets[offset])
            message = envelope(
                value, len(result), retained=kind == "retained", is_map=kind == "map_report"
            )
            result.append(Sample(kind, message))
    for offset in range(50):
        original = envelope(packet(0, 8000 + offset, portnums_pb2.NODEINFO_APP, b""), len(result))
        if offset < 20:
            invalid = replace(original, payload=b"\xff")
        elif offset < 35:
            invalid = replace(original, topic="synthetic/US/2/e/Synthetic/!00000001")
        else:
            invalid = replace(original, payload=b"")
        result.append(Sample("invalid_envelope", invalid))
    if len(result) != 1000:
        raise AssertionError("measurement sample cardinality changed")
    return tuple(result)


@contextmanager
def owned_database() -> Generator[Database]:
    path = os.environ.get("BUNNY_UI_TEST_DATABASE_CONFIG")
    if not path:
        raise ValueError("explicit fixture database configuration is required")
    config = json.loads(Path(path).read_text())
    if config.get("host") != "127.0.0.1" or config.get("fixture_only") is not True:
        raise ValueError("only an explicitly marked loopback fixture is allowed")
    url = URL.create(
        "postgresql+psycopg",
        username=config["user"],
        password=Path(config["password_file"]).read_text().strip(),
        host="127.0.0.1",
        port=config["port"],
        database=config["name"],
    )
    schema = "ht_measure_" + uuid4().hex
    control = Database(url)
    database = Database(url, schema=schema)
    created = False
    try:
        with control.engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
        created = True
        migrate(database)
        yield database
    finally:
        database.dispose()
        try:
            if created:
                with control.engine.begin() as connection:
                    connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        finally:
            control.dispose()


def storage(database: Database) -> dict[str, Any]:
    # Physical tables only. Each leaf includes its own indexes and TOAST once;
    # partitioned parents have no heap and are deliberately not double-counted.
    query = text("""
        SELECT c.relname,
               pg_table_size(c.oid) AS table_bytes,
               pg_indexes_size(c.oid) AS index_bytes,
               pg_total_relation_size(c.oid) AS total_bytes
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relkind = 'r'
        ORDER BY c.relname
    """)
    with database.session() as session:
        relations = [dict(row) for row in session.execute(query).mappings()]
        totals: dict[str, int] = {}
        for row in relations:
            name: str = row["relname"]
            group = "observation_history" if name.startswith("observation_history_") else name
            totals[group] = totals.get(group, 0) + row["total_bytes"]
        counts: dict[str, int] = {}
        # All identifiers here are fixed source constants, never config values.
        for name in sorted(
            INGEST_TABLES | {"node_projection", "node_identity_projection", "ui_event"}
        ):
            counts[name] = int(session.execute(text(f'SELECT count(*) FROM "{name}"')).scalar_one())
        return {
            "schema_total_bytes": sum(row["total_bytes"] for row in relations),
            "ingest_tables_total_bytes": sum(totals.get(name, 0) for name in INGEST_TABLES),
            "table_group_total_bytes": totals,
            "physical_relations": relations,
            "row_counts": counts,
        }


def drain(projector: Projector) -> int:
    for rounds in range(1, 101):
        if projector.run_once(limit=100) == 0:
            return rounds - 1
    raise RuntimeError("bounded measurement projector did not drain")


def source_hashes() -> dict[str, str]:
    paths = [Path(__file__).resolve()]
    for directory in (
        "backend/src/bunnyui",
        "backend/migrations",
        "plugins/meshtastic_mqtt/bunnyui_meshtastic_mqtt",
    ):
        paths.extend((ROOT / directory).rglob("*.py"))
    paths.extend(
        ROOT / name for name in ("uv.lock", "plugins/meshtastic_mqtt/fixtures/openssl-ctr.json")
    )
    return {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(paths)
    }


def host_properties(database: Database) -> dict[str, Any]:
    cpu_model = next(
        (
            line.partition(":")[2].strip()
            for line in Path("/proc/cpuinfo").read_text().splitlines()
            if line.startswith("model name")
        ),
        "unknown",
    )
    with database.session() as session:
        postgres_version = session.execute(text("SHOW server_version")).scalar_one()
        postgres_block_size = session.execute(text("SHOW block_size")).scalar_one()
    return {
        "system": platform.system(),
        "kernel": platform.release(),
        "machine": platform.machine(),
        "cpu_model": cpu_model,
        "logical_cpus": os.cpu_count(),
        "affinity_cpus": len(os.sched_getaffinity(0)),
        "physical_memory_bytes": os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES"),
        "python": platform.python_version(),
        "postgres_server_version": postgres_version,
        "postgres_block_size": int(postgres_block_size),
        "package_versions": {
            name: importlib.metadata.version(name)
            for name in ("sqlalchemy", "psycopg", "protobuf", "cryptography", "alembic")
        },
    }


def configure_source(database: Database) -> RuntimeSource:
    service = SourceService(PostgresSourceRepository(database), None)
    network = service.create_network("Fictional measurement network", "measurement", str(uuid4()))
    configured = service.save_source(
        MqttSettings(
            "Fictional measurement source",
            network.id,
            "127.0.0.1",
            ("synthetic/US/2/e/#", "synthetic/US/2/map/#"),
            enabled=True,
        ),
        None,
        "measurement",
        str(uuid4()),
    )
    return SourceRuntimeRepository(database).start_generation(configured.id, configured.revision)


def measure(database: Database, inputs: tuple[Sample, ...]) -> dict[str, Any]:
    runtime = configure_source(database)
    repository = PostgresIngestionRepository(database)
    decode_states: Counter[str] = Counter()
    invalid_reasons: Counter[str] = Counter()
    ingest_classes: Counter[str] = Counter()
    accepted = 0
    decode_seconds = append_seconds = 0.0
    with Projector(database) as projector:
        drain(projector)
        before = storage(database)
        for index, sample in enumerate(inputs):
            start = perf_counter()
            decoded = decode(sample.message, sample.keys)
            decode_seconds += perf_counter() - start
            if decoded.observation is None:
                invalid_reasons[decoded.reason or "unspecified"] += 1
                continue
            value = decoded.observation
            decode_states[value.decode_state] += 1
            ingest_classes[value.ingest_class] += 1
            start = perf_counter()
            repository.append(
                IngestionDelivery(
                    runtime.id,
                    runtime.generation,
                    runtime.generation,
                    runtime.settings.network_id,
                    f"measurement-{index:04}",
                    value,
                    restore_epoch=runtime.epoch,
                )
            )
            append_seconds += perf_counter() - start
            accepted += 1
        start = perf_counter()
        rounds = drain(projector)
        projection_seconds = perf_counter() - start
    views = PostgresObservationRepository(database)
    query = WorkspaceQuery(range=TimeRange(REFERENCE, REFERENCE + timedelta(hours=1)))
    start = perf_counter()
    workspace = views.read_workspace(query)
    elapsed = [perf_counter() - start]
    for _ in range(4):
        start = perf_counter()
        workspace = views.read_workspace(query)
        elapsed.append(perf_counter() - start)
    stats = asdict(workspace.statistics)
    expected = {"logical_packets": 701, "receptions": 800, "excluded_observations": 150}
    if accepted != 950 or any(stats[name] != value for name, value in expected.items()):
        raise AssertionError("synthetic input or authoritative counting contract changed")
    after = storage(database)
    if after["row_counts"]["ingestion_receipt"] != accepted or (
        after["row_counts"]["observation_history"] != accepted
    ):
        raise AssertionError("admitted synthetic records were not fully projected")
    schema_growth = after["schema_total_bytes"] - before["schema_total_bytes"]
    ingest_growth = after["ingest_tables_total_bytes"] - before["ingest_tables_total_bytes"]
    return {
        "host": host_properties(database),
        "input": {
            "deliveries": len(inputs),
            "categories": dict(Counter(sample.kind for sample in inputs)),
            "sha256": hashlib.sha256(
                b"".join(
                    sample.kind.encode()
                    + b"\0"
                    + sample.message.topic.encode()
                    + b"\0"
                    + sample.message.payload
                    + bytes([sample.message.retained])
                    for sample in inputs
                )
            ).hexdigest(),
            "fictional_radio_senders": 51,
            "fictional_gateway_claims": 2,
            "configured_sources": 1,
            "configured_networks": 1,
            "received_since": REFERENCE.isoformat(),
            "received_until_exclusive": (REFERENCE + timedelta(seconds=1000)).isoformat(),
            "known_key_fixture": "plugins/meshtastic_mqtt/fixtures/openssl-ctr.json",
        },
        "results": {
            "accepted": accepted,
            "invalid": sum(invalid_reasons.values()),
            "invalid_reasons": dict(invalid_reasons),
            "decode_states": dict(decode_states),
            "ingest_classes": dict(ingest_classes),
            "workspace_statistics": stats,
            "workspace_bounds": asdict(workspace.bounds),
            "workspace_json_bytes": len(json.dumps(asdict(workspace), default=str).encode()),
            "count_contract": expected,
        },
        "timing_seconds": {
            "decoder_sum": decode_seconds,
            "append_transactions_sum": append_seconds,
            "projection_including_commits": projection_seconds,
            "projection_nonempty_batches_of_at_most_100": rounds,
            "workspace_queries": elapsed,
            "workspace_first": elapsed[0],
            "workspace_warm_median": median(elapsed[1:]),
        },
        "storage": {
            "method": "pg_total_relation_size for every physical schema table, including each "
            "partition leaf, its indexes, and TOAST, without parent/index double counting",
            "baseline_after_configuration_projection": before,
            "after_observation_projection": after,
            "schema_growth_bytes": schema_growth,
            "ingest_tables_growth_bytes": ingest_growth,
            "schema_growth_bytes_per_accepted_delivery": schema_growth / accepted,
            "ingest_tables_growth_bytes_per_accepted_delivery": ingest_growth / accepted,
            "ingest_tables_total_bytes_per_accepted_delivery": (
                after["ingest_tables_total_bytes"] / accepted
            ),
            "denominator": "950 admitted deliveries, each retained as a receipt and history "
            "row, plus its committed work; logical/key rows are separately counted",
        },
    }


def measure_worker_backlog(database: Database) -> dict[str, Any]:
    """Observe the actual worker's full batches without adding an idle delay."""
    runtime = configure_source(database)
    with Projector(database) as projector:
        drain(projector)
    repository = PostgresIngestionRepository(database)
    views = PostgresObservationRepository(database)
    start = perf_counter()
    for index in range(1000):
        native = 0x12340000 + index % 50
        wire = packet(
            index,
            100000 + index,
            portnums_pb2.NODEINFO_APP,
            mesh_pb2.User(
                id=f"!{native:08x}", long_name=f"Fictional backlog {index % 50:02}"
            ).SerializeToString(),
        )
        decoded = decode(envelope(wire, index))
        if decoded.observation is None:
            raise AssertionError("fictional worker input was not decoded")
        repository.append(
            IngestionDelivery(
                runtime.id,
                runtime.generation,
                runtime.generation,
                runtime.settings.network_id,
                f"worker-backlog-{index:04}",
                decoded.observation,
                restore_epoch=runtime.epoch,
            )
        )
    seed_seconds = perf_counter() - start
    before = views.read_snapshot()
    if before.pending_work != 1000 or before.oldest_pending_at is None:
        raise AssertionError("actual worker requires the complete isolated backlog")
    counts: list[int] = []
    batch_seconds: list[float] = []
    polling_processed_counts: list[int] = []
    stop = Event()
    run_once, wait = Projector.run_once, stop.wait

    def record_batch(projector: Projector, limit: int = 100) -> int:
        started = perf_counter()
        result = run_once(projector, limit)
        batch_seconds.append(perf_counter() - started)
        counts.append(result)
        if result == 0:
            stop.set()
        return result

    def record_poll(seconds: float | None = None) -> bool:
        polling_processed_counts.append(sum(counts))
        return wait(seconds)

    timeout = Timer(60, stop.set)
    timeout.daemon = True
    with (
        patch.object(Projector, "run_once", record_batch),
        patch.object(stop, "wait", record_poll),
    ):
        timeout.start()
        start = perf_counter()
        try:
            run_worker(database, stop)
            elapsed = perf_counter() - start
        finally:
            stop.set()
            timeout.cancel()
            timeout.join(timeout=1)
    after = views.read_snapshot()
    if counts != [100] * 10 + [0] or polling_processed_counts != [1000]:
        raise AssertionError("actual worker polled before draining its full batches")
    if (
        after.pending_work != 0
        or after.oldest_pending_at is not None
        or after.projection_lag_seconds is not None
    ):
        raise AssertionError("actual worker left pending work or stale lag metadata")
    workspace = views.read_workspace(
        WorkspaceQuery(range=TimeRange(REFERENCE, REFERENCE + timedelta(hours=1)))
    )
    if (
        workspace.statistics.logical_packets != 1000
        or workspace.statistics.receptions != 1000
        or workspace.statistics.excluded_observations != 0
    ):
        raise AssertionError("actual worker did not project all accepted fictional receipts")
    return {
        "scenario": "Separate fresh schema, 1,000 unique fictional live NodeInfo receipts, "
        "one source, one network, 50 sender identities, and two gateway claims",
        "worker": "bunnyui.runtime.roles.run_worker",
        "default_poll_seconds": 1.0,
        "stop_deadline_seconds": 60,
        "seed_decode_and_admission_seconds": seed_seconds,
        "worker_elapsed_seconds": elapsed,
        "actual_batch_counts": counts,
        "actual_batch_seconds": batch_seconds,
        "processed_at_each_poll": polling_processed_counts,
        "pending_before": before.pending_work,
        "oldest_pending_before": before.oldest_pending_at.isoformat(),
        "projection_lag_seconds_before": before.projection_lag_seconds,
        "pending_after": after.pending_work,
        "oldest_pending_after": after.oldest_pending_at,
        "projection_lag_seconds_after": after.projection_lag_seconds,
        "workspace_statistics_after": asdict(workspace.statistics),
        "method": "Production worker and database calls run unchanged. Observation wrappers "
        "delegate each Projector.run_once and Event.wait, recording actual results. Stop is "
        "set only after the real empty batch, so the terminal idle poll returns immediately.",
        "limits": "Pre-admitted finite backlog only, not sustained concurrent ingestion. "
        "No broker, supervisor, eight-source process memory, or container RSS measurement.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=OUTPUT)
    arguments = parser.parse_args()
    try:
        inputs = samples()
        with owned_database() as database:
            report = measure(database, inputs)
        with owned_database() as database:
            report["worker_backlog"] = measure_worker_backlog(database)
        report.update(
            {
                "kind": "synthetic isolated fixture measurement",
                "measured_at": datetime.now(UTC).isoformat(),
                "schema_cleanup_completed": True,
                "source_sha256": source_hashes(),
                "reproduce": "BUNNY_UI_TEST_DATABASE_CONFIG=<owned-loopback-fixture.json> "
                "flock /tmp/bunny-ui-m3a/heavy.lock .venv/bin/python scripts/measure_mqtt.py",
                "limitations": [
                    "One Linux host and one local fixture PostgreSQL instance; no overall "
                    "throughput, disk-growth forecast, radio, or hardware claim.",
                    "No real broker/socket, transport, network latency, spool, TLS, or "
                    "source-supervisor cost; production decoder and durable pipeline only.",
                    "Known-key inputs repeat one independent OpenSSL interoperability vector "
                    "across two gateway claims; this is not 100 distinct encrypted packets.",
                    "Serial append transactions finish before batched projection. Timings "
                    "exclude fixture setup, migration, configuration, and report serialization.",
                    "Post-projection physical allocation includes indexes, TOAST, unused page "
                    "space, and dead versions before VACUUM. WAL and catalog storage excluded.",
                    "Small-sample allocation and metadata duplication affect amortized bytes. "
                    "Retention, rollups, long-duration growth, and planner work remain "
                    "future work.",
                    "Input receive times are fixed synthetic claims. Current host UTC determines "
                    "migration precreated partitions and operational service timestamps.",
                    "Five sequential workspace queries share an already used database cache; "
                    "the first query is not a cold-disk benchmark.",
                    "The separate actual-worker scenario drains a finite pre-admitted backlog. "
                    "Sustained concurrent ingestion and eight-source process/container memory "
                    "remain unmeasured.",
                ],
                "research": [
                    {
                        "url": "https://www.postgresql.org/docs/19/functions-admin.html",
                        "verified": "2026-12-23",
                        "method": "Context7 PostgreSQL 19 documentation",
                        "supports": "pg_total_relation_size includes indexes and TOAST; "
                        "partition storage requires summing physical children",
                    }
                ],
            }
        )
        arguments.output.parent.mkdir(parents=True, exist_ok=True)
        arguments.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        print("Synthetic MQTT measurement completed; owned schema removed.")
        return 0
    except Exception as error:
        # Never expose connection strings, SQL parameters, key bytes, or credentials.
        print(f"Synthetic MQTT measurement failed ({type(error).__name__}).", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
