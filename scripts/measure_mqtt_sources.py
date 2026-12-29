"""Measure a bounded MQTT burst and concurrent saved-source checks inside the owned Docker limit.

Run under the shared heavy-command lock. Fresh app and broker fixtures only;
no preexisting service, operational configuration, or live broker is accepted.
Docker network/inspect/exec syntax was checked through Context7 on 2026-12-23.
https://docs.kernel.org/admin-guide/cgroup-v2.html documents memory accounting.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import platform
import subprocess
import sys
import time
from collections import Counter
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [
    str(ROOT),
    str(ROOT / "backend/src"),
    str(ROOT / "plugins/meshtastic_mqtt"),
    str(ROOT / "plugins/meshtastic"),
    str(ROOT / "plugins/meshtastic_direct"),
    str(ROOT / "plugins/radio_io"),
    str(ROOT / "plugins/meshcore"),
]

import aiomqtt  # noqa: E402
from bunnyui.domain.sources import MqttSettings  # noqa: E402
from bunnyui.runtime.config import read_secret_file  # noqa: E402
from bunnyui.security.secret_fingerprints import HmacSecretFingerprinter  # noqa: E402
from bunnyui.security.secrets import HpkeSecretSealer  # noqa: E402
from bunnyui.services.sources import SourceService  # noqa: E402
from bunnyui.storage.database import Database  # noqa: E402
from bunnyui.storage.ingest_tables import (  # noqa: E402
    IngestionReceiptRow,
    LogicalPacketRow,
    ObservationHistoryRow,
)
from bunnyui.storage.source_tables import SourceConfigurationRow  # noqa: E402
from bunnyui.storage.sources import PostgresSourceRepository  # noqa: E402
from bunnyui_meshtastic_mqtt.generated.meshtastic import (  # noqa: E402
    mesh_pb2,
    mqtt_pb2,
    portnums_pb2,
)
from sqlalchemy import func, select  # noqa: E402
from sqlalchemy.engine import URL  # noqa: E402

from deploy.fixture import (  # noqa: E402
    HarnessError,
    Stack,
    initialize,
    load,
    local_environment,
    require_local_engine,
)
from deploy.mqtt_fixture import BrokerFixture, owned_broker  # noqa: E402

OUTPUT = ROOT / "docs/implementation/2026-12-23-mqtt-source-resources.json"
SOURCE_COUNT = 4
CONNECTOR_MEMORY_BYTES = 1024 * 1024 * 1024
PACKET_COUNT = 10

PROBE = r"""
import json, os
from pathlib import Path
root = Path('/sys/fs/cgroup')
def scalar(name):
    value = (root/name).read_text().strip()
    return int(value) if value != 'max' else value
def pairs(name):
    return {key:int(value) for key,value in
            (line.split() for line in (root/name).read_text().splitlines())}
processes=[]
for path in Path('/proc').iterdir():
    if not path.name.isdigit():
        continue
    try:
        status=dict(line.split(':',1) for line in (path/'status').read_text().splitlines()
                    if ':' in line)
        cmd=(path/'cmdline').read_bytes()
        role=('measurement_reader' if int(path.name)==os.getpid() else
              'source_child' if b'--multiprocessing-fork' in cmd else
              'resource_tracker' if b'multiprocessing.resource_tracker' in cmd else
              'supervisor' if b'bunnyui.runtime.cli' in cmd and b'connectors' in cmd else
              'healthcheck' if b'bunnyui.runtime.database_health' in cmd else
              'init_or_other')
        processes.append(dict(pid=int(path.name),parent_pid=int(status['PPid']),role=role,
                              rss_kib=int(status.get('VmRSS','0 kB').split()[0]),
                              threads=int(status.get('Threads','0'))))
    except (OSError,KeyError,ValueError,ProcessLookupError):
        continue
print(json.dumps(dict(uid=os.getuid(),memory_current=scalar('memory.current'),
    memory_peak=scalar('memory.peak'),memory_max=scalar('memory.max'),
    memory_swap_current=scalar('memory.swap.current'),memory_swap_max=scalar('memory.swap.max'),
    memory_events=pairs('memory.events'),pids_current=scalar('pids.current'),
    pids_max=scalar('pids.max'),cpu_max=(root/'cpu.max').read_text().strip(),
    memory_stat={key:value for key,value in pairs('memory.stat').items()
                 if key in {'anon','file','kernel','slab','pgmajfault','pswpin','pswpout'}},
    processes=sorted(processes,key=lambda item:item['pid']))))
"""


def docker(*arguments: str) -> str:
    require_local_engine()
    result = subprocess.run(
        ["docker", *arguments],
        cwd=ROOT,
        env=local_environment(),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    if result.returncode:
        raise HarnessError("Owned source-resource measurement Docker operation failed")
    return result.stdout


def inspect(kind: str, identifier: str) -> dict[str, Any]:
    return json.loads(docker(kind, "inspect", identifier))[0]


def owned_container(project: str, service: str, identifier: str) -> dict[str, Any]:
    data = inspect("container", identifier)
    labels = data["Config"]["Labels"]
    if (
        labels.get("com.docker.compose.project") != project
        or labels.get("com.docker.compose.service") != service
    ):
        raise HarnessError("Refusing to inspect a container outside the owned fixture service")
    return data


def verify_stack_resources(stack: Stack) -> None:
    load(stack.directory)
    for kind in ("container", "network", "volume"):
        identifiers = docker(
            kind,
            "ls",
            *(["--all"] if kind == "container" else []),
            "--quiet",
            "--filter",
            f"label=com.docker.compose.project={stack.project}",
        ).split()
        for identifier in identifiers:
            resource = inspect(kind, identifier)
            labels = resource["Config"]["Labels"] if kind == "container" else resource["Labels"]
            if labels.get("com.docker.compose.project") != stack.project:
                raise HarnessError("Refusing to clean a resource outside the owned app fixture")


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


def connector(stack: Stack) -> tuple[str, dict[str, Any]]:
    identifier = stack.compose("ps", "--all", "--quiet", "connectors").strip()
    if not identifier or "\n" in identifier:
        raise HarnessError("Expected exactly one owned connectors container")
    data = owned_container(stack.project, "connectors", identifier)
    host = data["HostConfig"]
    if (
        host["Memory"] != CONNECTOR_MEMORY_BYTES
        or host["NanoCpus"] != 1_000_000_000
        or host["PidsLimit"] != 64
    ):
        raise HarnessError("The measurement requires configured 1 GiB, one CPU, and 64 PID limits")
    if host["MemorySwap"] != host["Memory"]:
        raise HarnessError("The connector measurement requires an explicit zero-swap limit")
    if data["Config"]["User"] != f"{stack.uid}:{stack.gid}" or stack.uid == 0:
        raise HarnessError("The measurement must run as the fixture's non-root user")
    return identifier, data


def attach(stack: Stack, broker: BrokerFixture, identifier: str) -> str:
    broker_id = broker.compose("ps", "--quiet", "broker").strip()
    container = owned_container(broker.project, "broker", broker_id)
    if container["Config"]["Labels"].get("org.bunnyui.owner") != broker.project:
        raise HarnessError("The broker lacks the explicit fixture ownership label")
    network = broker.project + "_fixture"
    data = inspect("network", network)
    labels = data["Labels"]
    if (
        labels.get("org.bunnyui.owner") != broker.project
        or labels.get("org.bunnyui.fixture") != "mqtt-v1"
    ):
        raise HarnessError("Refusing to attach to a network outside the owned broker fixture")
    aliases = container["NetworkSettings"]["Networks"][network]["Aliases"]
    if "broker" not in aliases:
        raise HarnessError("The broker endpoint must already own the broker network alias")
    owned_container(stack.project, "connectors", identifier)
    docker("network", "connect", network, identifier)
    return network


def database_for(stack: Stack) -> Database:
    metadata = json.loads((stack.directory / "connection.json").read_text())
    if (
        not metadata.get("fixture_only")
        or metadata["project"] != stack.project
        or metadata["host"] != "127.0.0.1"
    ):
        raise HarnessError("The measurement requires this owned loopback database")
    return Database(
        URL.create(
            "postgresql+psycopg",
            username=metadata["user"],
            password=read_secret_file(metadata["password_file"]),
            host=metadata["host"],
            port=metadata["port"],
            database=metadata["name"],
        )
    )


def seed(database: Database, stack: Stack, broker: BrokerFixture, source_count: int) -> list[str]:
    secret_dir = stack.directory / "secrets"
    service = SourceService(
        PostgresSourceRepository(database),
        HpkeSecretSealer(
            "master-v1",
            base64.b64decode(read_secret_file(secret_dir / "master_public_key"), validate=True),
        ),
        HmacSecretFingerprinter(
            base64.b64decode(read_secret_file(secret_dir / "fingerprint_key"), validate=True)
        ),
    )
    network = service.create_network(
        "Synthetic resource measurement", "synthetic-resource", uuid4().hex
    )
    credentials = ("subscriber", read_secret_file(broker.directory / "subscriber.password"))
    sources: list[str] = []
    for index in range(source_count):
        source_id = f"resource-source-{index + 1}"
        service.save_source(
            MqttSettings(
                f"Synthetic Source {index + 1}",
                network.id,
                "broker",
                (broker.prefix + "/2/e/#",),
                port=1883,
                tls=False,
                allow_insecure=True,
                enabled=True,
            ),
            credentials,
            "synthetic-resource",
            uuid4().hex,
            source_id=source_id,
        )
        sources.append(source_id)
    return sources


def wire(packet_id: int) -> bytes:
    packet = mesh_pb2.MeshPacket(id=packet_id, to=0xFFFFFFFF, hop_start=3, hop_limit=3)
    setattr(packet, "from", 0x12345678)
    packet.decoded.portnum = portnums_pb2.NODEINFO_APP
    packet.decoded.payload = mesh_pb2.User(
        id="!12345678", long_name="Synthetic Resource Node"
    ).SerializeToString()
    return mqtt_pb2.ServiceEnvelope(
        packet=packet, channel_id="Synthetic", gateway_id="!aabbccdd"
    ).SerializeToString()


async def publish(broker: BrokerFixture) -> None:
    metadata = json.loads(broker.connection_file.read_text())
    async with aiomqtt.Client(
        "127.0.0.1",
        metadata["port"],
        username="publisher",
        password=read_secret_file(broker.directory / "publisher.password"),
        identifier="fixture-resource-publisher",
        timeout=5,
    ) as client:
        for packet_id in range(1, PACKET_COUNT + 1):
            await client.publish(broker.prefix + "/2/e/Synthetic/!aabbccdd", wire(packet_id), qos=1)


def db_counts(database: Database) -> dict[str, Any]:
    with database.session("REPEATABLE READ") as session:
        return dict(
            receipts=session.scalar(select(func.count()).select_from(IngestionReceiptRow)) or 0,
            projected_receipts=session.scalar(
                select(func.count())
                .select_from(IngestionReceiptRow)
                .where(IngestionReceiptRow.projected_at.is_not(None))
            )
            or 0,
            logical_packets=session.scalar(select(func.count()).select_from(LogicalPacketRow)) or 0,
            receptions=session.scalar(select(func.count()).select_from(ObservationHistoryRow)) or 0,
            per_source={
                source_id: count
                for source_id, count in session.execute(
                    select(IngestionReceiptRow.source_id, func.count()).group_by(
                        IngestionReceiptRow.source_id
                    )
                )
            },
            generations={
                row.id: row.generation for row in session.scalars(select(SourceConfigurationRow))
            },
        )


def health(database: Database) -> list[dict[str, Any]]:
    return [
        dict(id=source.id, revision=source.revision, **asdict(source.health))
        for source in PostgresSourceRepository(database).sources()
    ]


def probe(stack: Stack, identifier: str) -> dict[str, Any]:
    owned_container(stack.project, "connectors", identifier)
    result = json.loads(docker("exec", identifier, "python", "-c", PROBE))
    if (
        result["uid"] != stack.uid
        or result["memory_max"] != CONNECTOR_MEMORY_BYTES
        or result["memory_swap_current"] != 0
        or result["memory_swap_max"] != 0
    ):
        raise HarnessError("Cgroup probe did not run within the configured non-root limit")
    return result


def check_resources(
    database: Database, stack: Stack, identifier: str, record: dict[str, Any]
) -> dict[str, Any]:
    """Exercise two saved checks while preserving every original collector."""
    service = SourceService(PostgresSourceRepository(database), None)
    before = probe(stack, identifier)
    generations = db_counts(database)["generations"]
    original = {row["pid"] for row in before["processes"] if row["role"] == "source_child"}
    checks = [
        service.enqueue_check(f"resource-source-{index}", "synthetic-resource", uuid4().hex)
        for index in (1, 2)
    ]
    observations: list[dict[str, Any]] = []
    record.update(
        status="incomplete",
        before_probe=before,
        before_generations=generations,
        observations=observations,
        checks=[asdict(row) for row in checks],
    )
    started = time.monotonic()
    last_recorded = 0.0
    previous: set[int] = set()
    maximum = 0
    current: list[dict[str, Any]] = []
    while time.monotonic() - started < 60:
        snapshot = probe(stack, identifier)
        children = {row["pid"] for row in snapshot["processes"] if row["role"] == "source_child"}
        maximum = max(maximum, len(children))
        elapsed = time.monotonic() - started
        if children != previous or elapsed - last_recorded >= 2:
            observations.append(dict(elapsed_seconds=round(elapsed, 3), **snapshot))
            previous, last_recorded = children, elapsed
        current = [asdict(service.check(check.id)) for check in checks]
        record["checks"] = current
        record["max_spawned_children"] = maximum
        if all(row["state"] in {"succeeded", "failed", "superseded", "expired"} for row in current):
            break
        time.sleep(0.25)
    time.sleep(10)
    final = probe(stack, identifier)
    survivors = {row["pid"] for row in final["processes"] if row["role"] == "source_child"}
    final_counts = db_counts(database)
    passed = (
        all(row["state"] == "succeeded" for row in current)
        and maximum >= len(original) + 2
        and survivors == original
        and generations == final_counts["generations"]
        and not final["memory_events"].get("oom_kill", 0)
        and all(row["state"] == "subscribed" for row in health(database))
    )
    record.update(
        status="passed" if passed else "failed",
        checks=current,
        before_probe=before,
        before_generations=generations,
        observations=observations,
        max_spawned_children=maximum,
        final_probe=final,
        final_counts=final_counts,
        final_health=health(database),
    )
    return record


def measure(
    stack: Stack, broker: BrokerFixture, observe_seconds: int, source_count: int
) -> dict[str, Any]:
    stack.up(build=True)
    stack.database_up()
    identifier, metadata = connector(stack)
    network = attach(stack, broker, identifier)
    database = database_for(stack)
    snapshots: list[dict[str, Any]] = []
    started = time.monotonic()
    report: dict[str, Any] = dict(
        status="failed",
        started_at=datetime.now(UTC).isoformat(),
        host_architecture=platform.machine(),
        sources_requested=source_count,
        packets_published=0,
        expected_receipts=source_count * PACKET_COUNT,
        limits=dict(
            memory_bytes=metadata["HostConfig"]["Memory"],
            nano_cpus=metadata["HostConfig"]["NanoCpus"],
            pids=metadata["HostConfig"]["PidsLimit"],
            memory_swap_bytes=metadata["HostConfig"]["MemorySwap"],
        ),
        image_id=metadata["Image"],
        observations=snapshots,
    )
    try:
        report["stage"] = "source_startup"
        snapshots.append(
            dict(stage="before_sources", elapsed_seconds=0, **probe(stack, identifier))
        )
        source_ids = seed(database, stack, broker, source_count)
        deadline = time.monotonic() + 90
        while time.monotonic() < deadline:
            states = health(database)
            if len(states) == source_count and all(
                item["state"] == "subscribed" for item in states
            ):
                break
            snapshot: dict[str, Any] = dict(
                stage="starting",
                elapsed_seconds=round(time.monotonic() - started, 3),
                **probe(stack, identifier),
            )
            snapshots.append(snapshot)
            if snapshot["memory_events"].get("oom_kill", 0):
                raise HarnessError("Requested sources exceeded the owned connector memory limit")
            time.sleep(2)
        else:
            raise HarnessError("Requested sources did not all subscribe within 90 seconds")
        snapshots.append(
            dict(
                stage="subscribed",
                elapsed_seconds=round(time.monotonic() - started, 3),
                **probe(stack, identifier),
            )
        )
        if (
            Counter(process["role"] for process in snapshots[-1]["processes"])["source_child"]
            != source_count
        ):
            raise HarnessError("Source health was not backed by the requested child processes")
        report["stage"] = "synthetic_burst"
        asyncio.run(publish(broker))
        report["packets_published"] = PACKET_COUNT
        observed = time.monotonic()
        deadline = observed + observe_seconds
        while time.monotonic() < deadline:
            snapshot = dict(
                stage="after_burst",
                elapsed_seconds=round(time.monotonic() - started, 3),
                **probe(stack, identifier),
            )
            snapshots.append(snapshot)
            if snapshot["memory_events"].get("oom_kill", 0):
                raise HarnessError("An owned connector process was killed by memory pressure")
            print(
                f"Synthetic source measurement: {round(time.monotonic() - observed)}s observed; "
                f"{snapshot['memory_current'] // 1024 // 1024} MiB current.",
                flush=True,
            )
            time.sleep(min(10, max(0, deadline - time.monotonic())))
        report["stage"] = "concurrent_checks"
        checks_report: dict[str, Any] = {}
        report["concurrent_checks"] = checks_report
        check_resources(database, stack, identifier, checks_report)
        if report["concurrent_checks"]["status"] != "passed":
            raise HarnessError("Two checks failed or disrupted the existing collectors")
        report["counts"] = db_counts(database)
        report["source_health"] = health(database)
        report["source_ids"] = source_ids
        report["observation_seconds"] = round(time.monotonic() - observed, 3)
        report["final_probe"] = probe(stack, identifier)
        if (
            report["final_probe"]["memory_events"].get("oom_kill", 0)
            or Counter(process["role"] for process in report["final_probe"]["processes"])[
                "source_child"
            ]
            != source_count
        ):
            raise HarnessError("Source processes did not survive the bounded observation")
        counts = report["counts"]
        if (
            counts["receipts"] != source_count * PACKET_COUNT
            or counts["projected_receipts"] != source_count * PACKET_COUNT
            or counts["receptions"] != source_count * PACKET_COUNT
            or counts["logical_packets"] != 10
            or len(counts["per_source"]) != source_count
            or set(counts["per_source"].values()) != {10}
        ):
            raise HarnessError(
                "The bounded burst did not produce the expected receptions and ten logical packets"
            )
        if any(
            item["state"] != "subscribed"
            or item["received"] != 10
            or item["decoded"] != 10
            or item["dropped"]
            or item["recorded_loss"]
            for item in report["source_health"]
        ):
            raise HarnessError("A synthetic source did not retain healthy complete burst counters")
        if any(value != 1 for value in counts["generations"].values()):
            raise HarnessError(
                "A synthetic source process restarted during the bounded observation"
            )
        report["status"] = "passed"
        report["stage"] = "complete"
    except KeyboardInterrupt:
        report["status"] = "canceled"
        report["failure"] = "measurement_canceled"
    except Exception:
        report["failure"] = "bounded_source_resource_check_failed"
        with suppress(Exception):
            report["counts"] = db_counts(database)
            report["source_health"] = health(database)
            report["final_probe"] = probe(stack, identifier)
    finally:
        final_container = owned_container(stack.project, "connectors", identifier)
        report["container_restart_count"] = final_container["RestartCount"]
        state = final_container["State"]
        report["final_container_state"] = {
            key: state[key] for key in ("Running", "OOMKilled", "ExitCode")
        }
        database.dispose()
        owned_container(stack.project, "connectors", identifier)
        docker("network", "disconnect", network, identifier)
    report["elapsed_seconds"] = round(time.monotonic() - started, 3)
    final = report.get("final_probe")
    if final is not None:
        report["resource_summary"] = dict(
            memory_limit_bytes=final["memory_max"],
            memory_peak_bytes=final["memory_peak"],
            memory_headroom_bytes=final["memory_max"] - final["memory_peak"],
            memory_headroom_fraction=round(1 - final["memory_peak"] / final["memory_max"], 4),
            swap_current_bytes=final["memory_swap_current"],
            swap_limit_bytes=final["memory_swap_max"],
            memory_events=final["memory_events"],
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--observe-seconds", type=int, default=90)
    parser.add_argument("--sources", type=int, default=SOURCE_COUNT)
    args = parser.parse_args()
    if not 2 <= args.sources <= 8:
        raise HarnessError("Source count must be between two and eight")
    if not 15 <= args.observe_seconds <= 90:
        raise HarnessError("Observation duration must be between 15 and 90 seconds")
    stack = initialize(test=True, app_port=None, fixture_mode=False)
    report: dict[str, Any] = {
        "status": "failed",
        "failure": "fixture_startup_failed",
        "cleanup_complete": False,
    }
    owned_broker_fixture: BrokerFixture | None = None
    try:
        with owned_broker() as broker:
            owned_broker_fixture = broker
            report = measure(stack, broker, args.observe_seconds, args.sources)
    finally:
        verify_stack_resources(stack)
        stack.down(volumes=True)
        # Retry owned broker cleanup after removing the app container so a failed
        # network detach cannot strand a fixture network or claim cleanup.
        if owned_broker_fixture is not None:
            owned_broker_fixture.down()
        remaining = {
            "app": remaining_resources(stack.project, "com.docker.compose.project"),
        }
        if owned_broker_fixture is not None:
            remaining["broker"] = remaining_resources(
                owned_broker_fixture.project, "org.bunnyui.owner"
            )
        report["remaining_resources"] = remaining
        report["cleanup_complete"] = all(
            count == 0
            for resource_counts in remaining.values()
            for count in resource_counts.values()
        )
        if not report["cleanup_complete"]:
            report["status"] = "failed"
            report["failure"] = "owned_fixture_cleanup_incomplete"
        report["method"] = {
            "reproduce": (
                "flock /tmp/bunny-ui-m3a/heavy.lock uv run --locked python "
                f"scripts/measure_mqtt_sources.py --sources {args.sources} "
                f"--observe-seconds {args.observe_seconds}"
            ),
            "fixture_only": True,
            "observation_only": True,
            "memory_scope": (
                "Connector cgroup including configured health checks "
                "and read-only measurement probes."
            ),
            "pid_namespace": (
                "Connector container; source child PIDs are identified "
                "by the multiprocessing spawn marker."
            ),
            "limitations": [
                (
                    f"One bounded {args.sources}-source observation and ten-packet burst, "
                    "not sustained throughput capacity."
                ),
                "Sources share one owned broker, channel, and fictional logical network.",
                "Two saved-source checks overlap after the bounded observation interval.",
                "The connectors cgroup has no swap allowance.",
                "Cgroup memory includes page cache and measurement overhead; peak is not reset.",
            ],
            "sources": [
                "https://docs.kernel.org/admin-guide/cgroup-v2.html",
                "https://docs.docker.com/reference/cli/docker/network/connect/",
            ],
            "verified_at": datetime.now(UTC).isoformat(),
        }
        previous: dict[str, Any] = (
            json.loads(OUTPUT.read_text()) if OUTPUT.exists() else {"runs": []}
        )
        previous["runs"].append(report)
        OUTPUT.write_text(
            json.dumps(previous, indent=2, default=lambda value: value.isoformat()) + "\n"
        )
    cleanup_note = (
        "owned resources removed."
        if report.get("cleanup_complete")
        else "owned resource cleanup incomplete."
    )
    print(f"Synthetic source resource measurement {report['status']}; {cleanup_note}")
    return 0 if report["status"] == "passed" else 1


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print(
            "Synthetic source resource measurement failed; no operational configuration was read.",
            file=sys.stderr,
        )
        raise SystemExit(1) from None
