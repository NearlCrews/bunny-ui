"""Fictional replay data with explicit duplicates, origin exclusions, and gaps."""

from datetime import timedelta

from bunnyui.domain.workspace import (
    DEFAULT_RANGE,
    REFERENCE_TIME,
    Coverage,
    LinkRecord,
    PacketRecord,
    PositionRecord,
    ReceptionRecord,
    ReplayBatch,
)

RADIO = "fixture-meshtastic-radio"
MQTT = "fixture-mqtt"
CORE = "fixture-meshcore-companion"
BASE = "fixture-base"
RIDGE = "fixture-ridge"
REPEATER = "fixture-repeater"
PROVENANCE = "authored synthetic replay, not a live deduplication result"


def replay_batch() -> ReplayBatch:
    t = REFERENCE_TIME
    packets = (
        PacketRecord(
            "fixture-packet-1",
            "meshtastic",
            "fixture-meshtastic",
            RIDGE,
            BASE,
            42,
            "neighbor_info",
            PROVENANCE,
        ),
        PacketRecord(
            "fixture-packet-2",
            "meshtastic",
            "fixture-meshtastic",
            BASE,
            None,
            0,
            "position",
            PROVENANCE,
        ),
        PacketRecord(
            "fixture-packet-3",
            "meshtastic",
            "fixture-meshtastic",
            BASE,
            None,
            0,
            "telemetry",
            PROVENANCE,
        ),
        PacketRecord(
            "fixture-packet-4",
            "meshcore",
            "fixture-meshcore",
            REPEATER,
            None,
            None,
            "advertisement",
            PROVENANCE,
        ),
        PacketRecord(
            "fixture-packet-reused",
            "meshtastic",
            "fixture-meshtastic",
            RIDGE,
            None,
            42,
            "telemetry",
            "synthetic packet_id_reused, distinct authored payload",
        ),
        PacketRecord(
            "fixture-packet-cache",
            "meshtastic",
            "fixture-meshtastic",
            RIDGE,
            None,
            99,
            "node_info",
            PROVENANCE,
        ),
    )

    def reception(
        id: str,
        packet: str,
        source: str,
        minutes: int,
        ingest: str = "live",
        snr: float | None = None,
        rssi: float | None = None,
    ) -> ReceptionRecord:
        return ReceptionRecord(
            id,
            packet,
            source,
            BASE if source == RADIO else None,
            t - timedelta(minutes=minutes),
            "mqtt" if source == MQTT else "serial",
            ingest,
            "decoded",
            "unverified",
            source == MQTT,
            rssi,
            snr,
            "gateway_reported_reception" if source == MQTT else "local_reception",
            ingest in {"live", "delayed"},
        )

    receptions = (
        reception("fixture-rx-1", packets[0].id, RADIO, 90, snr=9, rssi=-105),
        reception("fixture-rx-duplicate", packets[0].id, RADIO, 89, "delayed", 0, 0),
        reception("fixture-rx-retained", packets[0].id, MQTT, 5, "retained", 25),
        reception("fixture-rx-cache-copy", packets[0].id, RADIO, 4, "cache", 25),
        reception("fixture-rx-2", packets[1].id, RADIO, 65, snr=None),
        reception("fixture-rx-3", packets[2].id, RADIO, 55, snr=-3),
        reception("fixture-rx-core", packets[3].id, CORE, 180),
        reception("fixture-rx-reused", packets[4].id, RADIO, 35, snr=4),
        reception("fixture-rx-cache", packets[5].id, RADIO, 2, "cache"),
    )
    links = (
        *tuple(
            LinkRecord(
                f"fixture-neighbor-{index}",
                RIDGE,
                BASE,
                BASE,
                RADIO,
                "reported_neighbor",
                snr,
                t - timedelta(minutes=100 - index),
                "synthetic Neighbor Info report; signal belongs to reported neighbor",
                "serial",
            )
            for index, snr in enumerate((0.0, None, -10.0))
        ),
        LinkRecord(
            "fixture-local-rx",
            RIDGE,
            BASE,
            BASE,
            RADIO,
            "local_reception",
            9.0,
            t - timedelta(minutes=90),
            "synthetic outer radio reception",
            "serial",
        ),
        LinkRecord(
            "fixture-trace",
            BASE,
            RIDGE,
            BASE,
            RADIO,
            "traceroute",
            None,
            t - timedelta(hours=20),
            "synthetic traceroute hop, not a direct RF measurement",
            "serial",
        ),
    )
    positions = (
        PositionRecord(
            "fixture-pos-base-old",
            BASE,
            11.0,
            45.0,
            100,
            t - timedelta(days=2),
            "synthetic fixed position",
        ),
        PositionRecord(
            "fixture-pos-base",
            BASE,
            11.1,
            45.1,
            20,
            t - timedelta(minutes=70),
            "synthetic position report",
        ),
        PositionRecord(
            "fixture-pos-ridge",
            RIDGE,
            11.1,
            45.1,
            None,
            t - timedelta(hours=15),
            "synthetic stale position",
        ),
        PositionRecord(
            "fixture-pos-unset",
            REPEATER,
            0,
            0,
            None,
            t - timedelta(minutes=5),
            "synthetic unset sentinel",
        ),
        PositionRecord(
            "fixture-pos-future",
            BASE,
            12.0,
            46.0,
            10,
            t + timedelta(hours=1),
            "synthetic future position",
        ),
    )
    coverage = (
        Coverage(
            RADIO, DEFAULT_RANGE.since, t - timedelta(hours=8), "connected", "Synthetic coverage"
        ),
        Coverage(
            RADIO, t - timedelta(hours=8), t - timedelta(hours=7), "gap", "Synthetic collector gap"
        ),
        Coverage(RADIO, t - timedelta(hours=7), t, "connected", "Synthetic coverage"),
        Coverage(
            MQTT,
            DEFAULT_RANGE.since,
            t,
            "limited",
            "Retained-only synthetic source; no live RF coverage",
        ),
        Coverage(CORE, DEFAULT_RANGE.since, t, "connected", "Synthetic companion coverage"),
    )
    return ReplayBatch(
        packets,
        receptions,
        positions,
        links,
        coverage,
        ((RADIO, "serial"), (MQTT, "mqtt"), (CORE, "serial")),
    )
