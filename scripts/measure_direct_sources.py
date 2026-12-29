"""Measure synthetic TCP collectors, one MQTT collector, and two saved checks.

Use only a fresh owned Docker stack. Run under the M3b heavy-command lock after
the implementation owner confirms the source freeze. No operational inputs.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import os
import platform
import subprocess
import sys
import time
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT),
    str(ROOT / "backend/src"),
    str(ROOT / "plugins/meshtastic"),
    str(ROOT / "plugins/meshtastic_mqtt"),
    str(ROOT / "plugins/meshtastic_direct"),
    str(ROOT / "plugins/radio_io"),
    str(ROOT / "plugins/meshcore"),
]

import aiomqtt  # noqa: E402
from bunnyui.domain.direct_sources import DirectSettings  # noqa: E402
from bunnyui.domain.sources import MqttSettings  # noqa: E402
from bunnyui.runtime.config import read_secret_file  # noqa: E402
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter  # noqa: E402
from bunnyui.security.secrets import HpkeSecretSealer  # noqa: E402
from bunnyui.services.sources import SourceService  # noqa: E402
from bunnyui.storage.database import Database  # noqa: E402
from bunnyui.storage.ingest_tables import (  # noqa: E402
    IngestionReceiptRow,
    ObservationHistoryRow,
)
from bunnyui.storage.source_tables import SourceConfigurationRow  # noqa: E402
from bunnyui.storage.sources import PostgresSourceRepository  # noqa: E402
from bunnyui_meshtastic.generated.meshtastic import (  # noqa: E402
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
)
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.engine import URL  # noqa: E402

from deploy.direct_fixture import (  # noqa: E402
    FIRST_NODE,
    FIRST_PORT,
    RADIO_COUNT,
    DirectFixture,
    owned_radios,
)
from deploy.fixture import (  # noqa: E402
    HarnessError,
    Stack,
    initialize,
    load,
    local_environment,
    require_local_engine,
)
from deploy.mqtt_fixture import BrokerFixture, owned_broker  # noqa: E402

OUTPUT = ROOT / "docs/implementation/2026-12-23-direct-source-resources.json"
MQTT_PACKETS = 10
MEMORY_LIMIT = 1024**3
ACTIVE_MQTT = "synthetic-mixed-mqtt"
CHECK_ONLY_MQTT = "synthetic-mixed-check-only"
PROBE = r"""
import json,os
from pathlib import Path
root=Path('/sys/fs/cgroup')
def scalar(name):
    text=(root/name).read_text().strip()
    return int(text) if text!='max' else text
def pairs(name):
    return {key:int(value) for key,value in
            (line.split() for line in (root/name).read_text().splitlines())}
processes=[]
for path in Path('/proc').iterdir():
    if not path.name.isdigit(): continue
    try:
        data=dict(line.split(':',1) for line in
                  (path/'status').read_text().splitlines() if ':' in line)
        command=(path/'cmdline').read_bytes()
        role=('measurement_reader' if int(path.name)==os.getpid() else
              'source_child' if b'--multiprocessing-fork' in command else
              'resource_tracker' if b'multiprocessing.resource_tracker' in command else
              'healthcheck' if b'bunnyui.runtime.database_health' in command else
              'supervisor' if b'bunnyui.runtime.cli' in command and b'connectors' in command else
              'init_or_other')
        processes.append(dict(pid=int(path.name),parent_pid=int(data['PPid']),role=role,
                              rss_kib=int(data.get('VmRSS','0 kB').split()[0]),
                              threads=int(data.get('Threads','0'))))
    except (OSError,ValueError,KeyError): pass
print(json.dumps(dict(uid=os.getuid(),
    **{name.replace('.','_'):scalar(name) for name in
       ('memory.current','memory.peak','memory.max','memory.swap.current','memory.swap.max',
        'pids.current','pids.max')},
    memory_events=pairs('memory.events'),cpu_stat=pairs('cpu.stat'),
    cpu_max=(root/'cpu.max').read_text().strip(),
    processes=sorted(processes,key=lambda row:row['pid']))))
"""


def docker(*arguments: str) -> str:
    require_local_engine()
    result = subprocess.run(
        ["docker", *arguments],
        cwd=ROOT,
        env=local_environment(),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if result.returncode:
        raise HarnessError("Owned mixed-source Docker operation failed")
    return result.stdout


def remaining_resources(project: str, label: str) -> dict[str, int]:
    return {
        kind: len(
            docker(
                kind,
                "ls",
                *(["--all"] if kind == "container" else []),
                "--quiet",
                "--filter",
                f"label={label}={project}",
            ).split()
        )
        for kind in ("container", "network", "volume")
    }


def container(stack: Stack) -> tuple[str, dict[str, Any]]:
    checked = load(stack.directory)
    if not checked.test or checked.fixture_mode:
        raise HarnessError("Mixed measurement requires a fresh test stack without replay mode")
    identifier = stack.compose("ps", "--all", "--quiet", "connectors").strip()
    if not identifier or "\n" in identifier:
        raise HarnessError("Expected one owned connectors container")
    data = json.loads(docker("container", "inspect", identifier))[0]
    labels = data["Config"]["Labels"]
    host = data["HostConfig"]
    if (
        labels.get("com.docker.compose.project") != stack.project
        or labels.get("com.docker.compose.service") != "connectors"
        or host["Memory"] != MEMORY_LIMIT
        or host["MemorySwap"] != MEMORY_LIMIT
        or host["NanoCpus"] != 1_000_000_000
        or host["PidsLimit"] != 64
        or data["Config"]["User"] != f"{stack.uid}:{stack.gid}"
        or stack.uid == 0
    ):
        raise HarnessError("Owned connectors do not match the expected non-root resource bound")
    return identifier, data


def probe(stack: Stack) -> dict[str, Any]:
    identifier, _ = container(stack)
    result = json.loads(docker("exec", identifier, "python", "-c", PROBE))
    if (
        result["uid"] != stack.uid
        or result["memory_max"] != MEMORY_LIMIT
        or result["memory_swap_max"] != 0
        or result["memory_swap_current"] != 0
        or result["pids_max"] != 64
        or result["cpu_max"] != "100000 100000"
    ):
        raise HarnessError("Cgroup accounting does not match the intended mixed-source bound")
    return result


def database_for(stack: Stack) -> Database:
    value = json.loads((stack.directory / "connection.json").read_text())
    if (
        value.get("fixture_only") is not True
        or value["project"] != stack.project
        or value["host"] != "127.0.0.1"
    ):
        raise HarnessError("Mixed-source measurement requires its owned loopback database")
    return Database(
        URL.create(
            "postgresql+psycopg",
            username=value["user"],
            password=read_secret_file(value["password_file"]),
            host=value["host"],
            port=value["port"],
            database=value["name"],
        )
    )


def service_for(database: Database, stack: Stack) -> SourceService:
    secrets = stack.directory / "secrets"
    return SourceService(
        PostgresSourceRepository(database),
        HpkeSecretSealer(
            "master-v1",
            base64.b64decode(
                read_secret_file(secrets / "master_public_key"),
                validate=True,
            ),
        ),
        HmacSecretFingerprinter(
            base64.b64decode(
                read_secret_file(secrets / "fingerprint_key"),
                validate=True,
            )
        ),
    )


def seed(service: SourceService, broker: BrokerFixture, direct_sources: int) -> None:
    network = service.create_network("Synthetic mixed sources", "synthetic-mixed", uuid4().hex)
    for index in range(direct_sources):
        service.save_direct_source(
            DirectSettings(
                f"Synthetic TCP {index + 1}",
                network.id,
                "tcp",
                "synthetic-radios",
                f"!{FIRST_NODE + index:08x}",
                port=FIRST_PORT + index,
                enabled=True,
                operation_timeout_seconds=5,
                handshake_timeout_seconds=30,
            ),
            "synthetic-mixed",
            uuid4().hex,
            source_id=f"synthetic-mixed-direct-{index + 1}",
        )
    for source_id, enabled in ((ACTIVE_MQTT, True), (CHECK_ONLY_MQTT, False)):
        service.save_source(
            MqttSettings(
                "Synthetic MQTT" if enabled else "Synthetic check-only MQTT",
                network.id,
                "broker",
                (broker.prefix + "/2/e/#",),
                port=1883,
                tls=False,
                allow_insecure=True,
                enabled=enabled,
            ),
            ("subscriber", read_secret_file(broker.directory / "subscriber.password")),
            "synthetic-mixed",
            uuid4().hex,
            source_id=source_id,
        )


async def publish(broker: BrokerFixture) -> None:
    settings = json.loads(broker.connection_file.read_text())
    async with aiomqtt.Client(
        "127.0.0.1",
        settings["port"],
        username="publisher",
        password=read_secret_file(broker.directory / "publisher.password"),
        identifier="fixture-mixed-publisher",
        timeout=5,
    ) as client:
        for index in range(MQTT_PACKETS):
            packet = mesh_pb2.MeshPacket(id=2000 + index, to=0xFFFFFFFF)
            setattr(packet, "from", 0x12345678)
            packet.decoded.portnum = portnums_pb2.NODEINFO_APP
            packet.decoded.payload = mesh_pb2.User(
                id="!12345678",
                long_name="Synthetic MQTT Peer",
            ).SerializeToString()
            envelope = mqtt_pb2.ServiceEnvelope(
                packet=packet,
                channel_id="Synthetic",
                gateway_id="!aabbccdd",
            )
            await client.publish(
                broker.prefix + "/2/e/Synthetic/!aabbccdd",
                envelope.SerializeToString(),
                qos=1,
            )


def health(database: Database) -> list[dict[str, Any]]:
    repository = PostgresSourceRepository(database)
    return [
        dict(id=row.id, enabled=row.settings.enabled, kind=kind, **asdict(row.health))
        for kind, rows in (("mqtt", repository.sources()), ("direct", repository.direct_sources()))
        for row in rows
    ]


def counts(database: Database) -> dict[str, Any]:
    with database.session("REPEATABLE READ") as session:
        return dict(
            receipts=session.scalar(select(func.count()).select_from(IngestionReceiptRow)) or 0,
            projected_receipts=session.scalar(
                select(func.count())
                .select_from(IngestionReceiptRow)
                .where(IngestionReceiptRow.projected_at.is_not(None))
            )
            or 0,
            receptions=session.scalar(select(func.count()).select_from(ObservationHistoryRow)) or 0,
            counted_receptions=session.scalar(
                select(func.count())
                .select_from(ObservationHistoryRow)
                .where(ObservationHistoryRow.counts_as_traffic)
            )
            or 0,
            counted_logical_packets=session.scalar(
                select(func.count(func.distinct(ObservationHistoryRow.logical_id))).where(
                    ObservationHistoryRow.counts_as_traffic
                )
            )
            or 0,
            excluded_receptions=session.scalar(
                select(func.count())
                .select_from(ObservationHistoryRow)
                .where(~ObservationHistoryRow.counts_as_traffic)
            )
            or 0,
            receipt_classes={
                key: value
                for key, value in session.execute(
                    select(IngestionReceiptRow.ingest_class, func.count()).group_by(
                        IngestionReceiptRow.ingest_class
                    )
                )
            },
            per_source={
                key: value
                for key, value in session.execute(
                    select(IngestionReceiptRow.source_id, func.count()).group_by(
                        IngestionReceiptRow.source_id
                    )
                )
            },
            generations={
                row.id: row.generation for row in session.scalars(select(SourceConfigurationRow))
            },
        )


def children(snapshot: dict[str, Any]) -> set[int]:
    return {row["pid"] for row in snapshot["processes"] if row["role"] == "source_child"}


def attach(stack: Stack, broker: BrokerFixture, radios: DirectFixture) -> list[str]:
    identifier, _ = container(stack)
    broker_network = broker.project + "_fixture"
    data = json.loads(docker("network", "inspect", broker_network))[0]
    if (
        data["Labels"].get("org.bunnyui.owner") != broker.project
        or data["Labels"].get("org.bunnyui.fixture") != "mqtt-v1"
    ):
        raise HarnessError("Mixed-source broker network lacks ownership labels")
    radios.owned("network", radios.network)
    connected: list[str] = []
    try:
        for network in (broker_network, radios.network):
            docker("network", "connect", network, identifier)
            connected.append(network)
        return connected
    except BaseException:
        for network in connected:
            docker("network", "disconnect", network, identifier)
        raise


def measure(
    stack: Stack,
    database: Database,
    broker: BrokerFixture,
    radios: DirectFixture,
    observe_seconds: int,
    report: dict[str, Any],
) -> None:
    service = service_for(database, stack)
    observations: list[dict[str, Any]] = []
    report["observations"] = observations
    started = time.monotonic()

    def capture(stage: str) -> dict[str, Any]:
        snapshot: dict[str, Any] = dict(
            stage=stage, elapsed_seconds=round(time.monotonic() - started, 3), **probe(stack)
        )
        observations.append(snapshot)
        if any(snapshot["memory_events"].get(key, 0) for key in ("oom", "oom_kill")):
            raise HarnessError("Mixed-source connector was killed by memory pressure")
        return snapshot

    report["stage"] = "source_startup"
    capture("before_sources")
    seed(service, broker, radios.radio_count)
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        current = health(database)
        snapshot = capture("source_startup")
        active = [row for row in current if row["enabled"]]
        if len(active) == radios.radio_count + 1 and all(
            row["state"] == ("connected" if row["kind"] == "direct" else "subscribed")
            for row in active
        ):
            break
        time.sleep(2)
    else:
        raise HarnessError("Mixed sources did not all verify within 90 seconds")
    original = children(snapshot)
    if len(original) != radios.radio_count + 1:
        raise HarnessError("Mixed source health must be backed by the requested collector children")
    generations = counts(database)["generations"]
    report["original_collector_pids"] = sorted(original)
    report["original_generations"] = generations
    report["stage"] = "burst_and_periodic_probe"
    asyncio.run(publish(broker))
    observed = time.monotonic()
    while time.monotonic() - observed < observe_seconds:
        capture("observation")
        time.sleep(min(5, max(0, observe_seconds - (time.monotonic() - observed))))

    report["stage"] = "two_overlapping_saved_mqtt_checks"
    checks = [
        service.enqueue_check(source_id, "synthetic-mixed", uuid4().hex)
        for source_id in (ACTIVE_MQTT, CHECK_ONLY_MQTT)
    ]
    maximum = 0
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        current_children = children(capture("concurrent_checks"))
        maximum = max(maximum, len(current_children))
        results = [asdict(service.check(row.id)) for row in checks]
        report["checks"] = results
        if all(row["state"] in {"succeeded", "failed", "superseded", "expired"} for row in results):
            break
        time.sleep(0.25)
    else:
        raise HarnessError("Saved MQTT checks did not finish within 60 seconds")
    report["maximum_simultaneous_children"] = maximum
    final_probe = capture("checks_completed")
    final_counts = counts(database)
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        final_probe = capture("settled")
        final_counts = counts(database)
        if (
            children(final_probe) == original
            and final_counts["receipts"] == final_counts["projected_receipts"]
        ):
            break
        time.sleep(1)
    final_health = health(database)
    fixture_status = radios.status()
    radio_stats = cast(dict[str, dict[str, int]], fixture_status["radios"])
    # Each fixture radio has one unchanged cached User field. Later probe copies
    # must be suppressed after its initial durable acknowledgement, not stored.
    expected_excluded = radios.radio_count
    expected_live = MQTT_PACKETS + radios.radio_count
    direct_health = {row["id"]: row for row in final_health if row["kind"] == "direct"}
    cache_validation = {
        f"synthetic-mixed-direct-{index + 1}": dict(
            emitted_cached_records=radio_stats[str(index)]["cached_records"],
            expected_stored_cache_records=1,
            expected_suppressed=radio_stats[str(index)]["cached_records"] - 1,
            reported_suppressed=direct_health[f"synthetic-mixed-direct-{index + 1}"][
                "snapshot_suppressed"
            ],
        )
        for index in range(radios.radio_count)
    }
    report.update(
        counts=final_counts,
        source_health=final_health,
        final_probe=final_probe,
        radio_fixture=fixture_status,
        observation_seconds=round(time.monotonic() - observed, 3),
        expected_counted_receptions=expected_live,
        expected_excluded_receptions=expected_excluded,
        cache_dedup_validation=cache_validation,
    )
    if (
        maximum < radios.radio_count + 3
        or children(final_probe) != original
        or any(row["state"] != "succeeded" for row in results)
        or final_counts["generations"] != generations
        or final_counts["receipts"] != expected_live + expected_excluded
        or final_counts["projected_receipts"] != expected_live + expected_excluded
        or final_counts["receptions"] != expected_live + expected_excluded
        or final_counts["counted_receptions"] != expected_live
        or final_counts["counted_logical_packets"] != expected_live
        or final_counts["excluded_receptions"] != expected_excluded
        or final_counts["per_source"]
        != {
            ACTIVE_MQTT: MQTT_PACKETS,
            **{f"synthetic-mixed-direct-{index + 1}": 2 for index in range(radios.radio_count)},
        }
        or any(
            row["reported_suppressed"] != row["expected_suppressed"]
            or row["expected_suppressed"] < 1
            for row in cache_validation.values()
        )
        or any(row["received"] != 2 or row["decoded"] != 2 for row in direct_health.values())
        or any(
            value != (0 if source == CHECK_ONLY_MQTT else 1)
            for source, value in generations.items()
        )
        or any(
            row["connections"] != 1
            or row["configuration_requests"] < 2
            or row["configuration_requests"] != row["completions"]
            or row["configuration_requests"] != row["cached_records"]
            or row["live_packets"] != 1
            or row["unsafe_requests"]
            for row in radio_stats.values()
        )
        or any(row["dropped"] or row["recorded_loss"] for row in final_health if row["enabled"])
        or any(
            row["state"] != ("connected" if row["kind"] == "direct" else "subscribed")
            for row in final_health
            if row["enabled"]
        )
    ):
        raise HarnessError("Mixed-source acceptance, overlap, probe, or ingestion counts failed")
    report["status"] = "passed"
    report["stage"] = "complete"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-seconds", type=int, default=75)
    parser.add_argument("--direct-sources", type=int, default=RADIO_COUNT)
    arguments = parser.parse_args()
    if not 65 <= arguments.observe_seconds <= 90:
        raise HarnessError("Observation interval must cover one periodic probe within65to90seconds")
    if not 1 <= arguments.direct_sources <= 4:
        raise HarnessError("Direct source count must be between one and four")
    report: dict[str, Any] = dict(
        status="failed",
        stage="fixture_startup",
        started_at=datetime.now(UTC).isoformat(),
        host_architecture=platform.machine(),
        host_kernel=platform.release(),
        host_cpu_count=os.cpu_count(),
        host_python=platform.python_version(),
        active_collectors=dict(direct_tcp=arguments.direct_sources, mqtt=1),
        concurrent_checks=2,
        checks_use_disabled_second_mqtt_row=True,
    )
    stack = initialize(test=True, app_port=None, fixture_mode=False)
    database: Database | None = None
    owned_broker_fixture: BrokerFixture | None = None
    owned_radio_fixture: DirectFixture | None = None
    try:
        stack.up(build=True)
        stack.database_up()
        _, metadata = container(stack)
        report["image_id"] = metadata["Image"]
        report["connector_limits"] = {
            key: metadata["HostConfig"][key]
            for key in ("Memory", "MemorySwap", "NanoCpus", "PidsLimit")
        }
        database = database_for(stack)
        with (
            owned_broker() as broker,
            owned_radios(metadata["Image"], radio_count=arguments.direct_sources) as radios,
        ):
            owned_broker_fixture, owned_radio_fixture = broker, radios
            networks = attach(stack, broker, radios)
            try:
                measure(stack, database, broker, radios, arguments.observe_seconds, report)
            finally:
                report["radio_fixture"] = radios.status()
                with suppress(HarnessError):
                    report["final_probe"] = probe(stack)
                identifier, final_container = container(stack)
                report["container_restart_count"] = final_container["RestartCount"]
                report["container_state"] = {
                    key: final_container["State"][key]
                    for key in ("Running", "OOMKilled", "ExitCode")
                }
                for network in networks:
                    docker("network", "disconnect", network, identifier)
    except KeyboardInterrupt:
        report["failure"] = "measurement_canceled"
    except Exception:
        report["failure"] = "synthetic_mixed_source_measurement_failed"
        if database is not None:
            with suppress(Exception):
                report["counts"] = counts(database)
                report["source_health"] = health(database)
    finally:
        if database is not None:
            database.dispose()
        load(stack.directory)
        stack.down(volumes=True)
        # Retry owned helpers after removing the app container, so a failed
        # network detach cannot strand a fixture network or claim cleanup.
        for fixture in (owned_radio_fixture, owned_broker_fixture):
            if fixture is not None:
                fixture.down()
        remaining = {
            "app": remaining_resources(stack.project, "com.docker.compose.project"),
        }
        for key, fixture in (("radios", owned_radio_fixture), ("broker", owned_broker_fixture)):
            if fixture is not None:
                remaining[key] = remaining_resources(fixture.project, "org.bunnyui.owner")
        report["remaining_resources"] = remaining
        report["cleanup_complete"] = all(
            count == 0
            for resource_counts in remaining.values()
            for count in resource_counts.values()
        )
        if not report["cleanup_complete"]:
            report["status"] = "failed"
            report["failure"] = "owned_fixture_cleanup_incomplete"
        report["method"] = dict(
            reproduce=(
                "flock /tmp/bunny-ui-m3b/heavy.lock uv run --locked python "
                f"scripts/measure_direct_sources.py --direct-sources {arguments.direct_sources} "
                f"--observe-seconds {arguments.observe_seconds}"
            ),
            fixture_only=True,
            observation_only=True,
            script_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            radio_fixture_sha256=hashlib.sha256(
                (ROOT / "deploy/direct_fixture.py").read_bytes()
            ).hexdigest(),
            memory_scope=(
                "Connector cgroup including supervisor, children, health checks, and read-only "
                "probes; excludes broker, fake radio, database, app, and worker containers."
            ),
            limitations=[
                "One bounded mixed-source trial, not sustained throughput or maximum capacity.",
                "No physical Bluetooth, serial radio, gateway, RF, or Tailscale acceptance.",
                "Fake radios supply one live packet per connection and answer local config probes.",
                "Each radio has one cached User field, unchanged across configuration probes.",
                "Stored cache counts require acknowledged snapshot deduplication; "
                "wire copies remain separately recorded.",
                "Ten MQTT packets and one live packet per direct source share a fictional network.",
                "Saved MQTT checks use distinct rows, with one pending check admitted per row.",
                "The second MQTT row is disabled and must never start a collector.",
                "Cgroup peak includes cache and measurement overhead and is not reset.",
            ],
        )
        if "final_probe" in report:
            final = report["final_probe"]
            report["resource_summary"] = dict(
                memory_limit_bytes=final["memory_max"],
                memory_peak_bytes=final["memory_peak"],
                memory_headroom_bytes=final["memory_max"] - final["memory_peak"],
                swap_current_bytes=final["memory_swap_current"],
                swap_limit_bytes=final["memory_swap_max"],
                memory_events=final["memory_events"],
                pids_max=final["pids_max"],
            )
        previous: dict[str, Any] = (
            json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {"runs": []}
        )
        previous["runs"].append(report)
        OUTPUT.write_text(
            json.dumps(previous, indent=2, default=lambda value: value.isoformat()) + "\n"
        )
    print(f"Synthetic mixed-source measurement {report['status']}; owned resources removed.")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("Synthetic mixed-source measurement failed.", file=sys.stderr)
        raise SystemExit(1) from None
