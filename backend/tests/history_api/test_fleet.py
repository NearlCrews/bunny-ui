"""Only attributable, observer-visible stored facts enter the fleet."""

from datetime import timedelta
from typing import Any
from uuid import uuid4

from bunnyui.domain.observations import utc_now
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.command_tables import CommandRow
from bunnyui.storage.ingest_tables import ObservationHistoryRow
from bunnyui.storage.models import NodeProjection
from bunnyui.storage.source_tables import (
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceGenerationRow,
    SourceHealthRow,
)
from sqlalchemy import func, select

from backend.tests.history_api.support import Harness, node_row, source_row
from backend.tests.retention.support import (
    NETWORK,
    NODE,
    OTHER_NETWORK,
    SENDER,
    SOURCE,
    open_days,
    packet,
    reception,
)


def test_inventory_pages_search_and_access_without_dispatch(harness: Harness) -> None:
    denied = harness.credential("radio:command")
    observer = harness.credential("observe:read")
    assert harness.get("/fleet", denied).status_code == 403
    assert harness.get("/fleet/absent", denied).status_code == 403
    assert harness.get("/fleet/absent", observer).status_code == 404
    assert harness.read("/fleet")["total"] == 0
    with harness.database.session() as session:
        session.add(source_row())
        session.flush()
        session.add_all(
            node_row(f"radio-{n:04}", "Meadow _%" if n in {7, 4999} else f"Brook {n}")
            for n in range(5000)
        )
    first = harness.read("/fleet", search="meadow _%", limit=1)
    assert first["total"] == 2 and first["items"][0]["id"] == "radio-0007"
    token = first["next_cursor"]
    last = harness.read("/fleet", search="meadow _%", limit=1, page_cursor=token)
    assert last["items"][0]["id"] == "radio-4999" and last["next_cursor"] is None
    assert harness.get("/fleet", attachment="other", page_cursor=token).status_code == 422
    assert harness.get("/fleet?limit=2&limit=3").status_code == 422
    assert harness.get("/fleet", search="X" * 121).status_code == 422
    assert harness.get("/fleet", search="\0").json()["total"] == 0
    page = harness.get("/fleet", observer).json()
    assert len(page["items"]) == 25 and page["total"] == 5000
    radio = harness.read("/fleet/radio-4999")
    assert radio == last["items"][0] and radio["management"] == "observation_only"
    assert radio["last_heard_at"] is None and radio["sources"] == radio["firmware_reports"] == []
    with harness.database.session() as session:
        assert session.scalar(select(func.count()).select_from(CommandRow)) == 0


def test_paths_heard_times_and_firmware_stay_with_the_exact_target(harness: Harness) -> None:
    now = utc_now()
    other = mesh_node_id(OTHER_NETWORK, SENDER)
    with harness.database.session() as session:
        session.add_all([source_row(), source_row("other-receiver")])
        session.flush()
        for id, net in ((NODE, NETWORK), (other, OTHER_NETWORK)):
            session.add(node_row(id, "Meadow", net))
            session.add(
                NodeIdentityRow(
                    id=id,
                    network_id=net,
                    native_id=SENDER,
                    identity_state="unverified",
                    notes=[],
                    metrics=[],
                )
            )
        session.add(packet("target-sent"))
        session.add_all(
            [
                reception(
                    "air", "target-sent", now, source_id="other-receiver", connection="serial"
                ),
                reception("internet", "target-sent", now - timedelta(minutes=1), via_mqtt=True),
                reception(
                    "cached", "target-sent", now + timedelta(days=2), counts_as_traffic=False
                ),
                reception(
                    "shared-advert",
                    "target-sent",
                    now + timedelta(days=1),
                    updates_sender_last_heard=False,
                ),
            ]
        )
        for net, version, sender in (
            (NETWORK, "2.8.1", SENDER),
            (NETWORK, "gateway", SENDER + 1),
            (OTHER_NETWORK, "2.9.0", SENDER),
        ):
            session.add(
                ObservationHistoryRow(
                    received_at=now,
                    receipt_id=str(uuid4()),
                    network_id=net,
                    source_id=SOURCE,
                    native_sender=SENDER,
                    packet_id=3,
                    logical_id=str(uuid4()),
                    counts_as_traffic=False,
                    possible_replay=False,
                    notes=[],
                    payload={
                        "node_claim": {"native_id": sender, "firmware": version},
                        "ingest_class": "map_report",
                        "private": "fictional-omitted-content",
                    },
                )
            )
    radios = harness.read("/fleet", search=f"!{SENDER:08X}")
    assert radios["total"] == 2
    shown = harness.read("/fleet/" + NODE)
    assert shown["last_heard_at"] == now.isoformat().replace("+00:00", "Z")
    assert [(s["transport"], s["state"]) for s in shown["sources"]] == [
        ("mqtt", None),
        ("serial", None),
    ]
    assert [f["version"] for f in shown["firmware_reports"]] == ["2.8.1"]
    other_radio = harness.read("/fleet", network=OTHER_NETWORK)["items"][0]
    assert other_radio["last_heard_at"] is None and other_radio["sources"] == []
    assert other_radio["firmware_reports"][0]["version"] == "2.9.0"


def test_bound_source_before_traffic_fenced_by_generation_network_and_identity(
    harness: Harness,
) -> None:
    now = utc_now()
    native = f"!{SENDER:08x}"
    key = "a9" * 32
    with harness.database.session() as session:
        session.add_all(
            [
                NetworkRow(id=NETWORK, name="Meadow Mesh", protocol="meshtastic"),
                NetworkRow(id="room", name="Room", protocol="meshcore"),
            ]
        )
        session.flush()
        for n, (kind, expected, reported, verified, net, revision) in enumerate(
            [
                ("direct", native, native, now, NETWORK, 1),
                ("meshcore", key, "meshcore:" + key, now, "room", 1),
                ("direct", native, "!76543210", now, NETWORK, 1),
                ("direct", native, native, now - timedelta(days=2), NETWORK, 1),
                ("direct", native, native, now, NETWORK, 2),
            ]
        ):
            id = f"connected-{n}"
            attr = "expected_node_id" if kind == "direct" else "expected_public_key"
            settings: dict[str, Any] = {
                "name": f"Field {n}",
                "transport": "serial" if kind == "direct" else "tcp",
                "enabled": True,
                attr: expected,
                "endpoint": "private.fixture.invalid",
            }
            session.add(
                SourceConfigurationRow(
                    id=id,
                    kind=kind,
                    network_id=net,
                    revision=1,
                    generation=2,
                    client_id=str(uuid4()),
                    settings=settings,
                )
            )
            session.add(
                SourceGenerationRow(
                    source_id=id,
                    network_id=net,
                    generation=2,
                    revision=revision,
                    started_at=now - timedelta(hours=1),
                )
            )
            session.add(
                SourceHealthRow(
                    id=id,
                    generation=2,
                    occurred_at=now,
                    payload={
                        "state": "connected",
                        "radio_verified_at": verified.isoformat(),
                        "radio_node_id": reported,
                        "radio_firmware": "2.8.3",
                        "private": "fictional-private",
                    },
                )
            )
    result = harness.read("/fleet", attachment="bound")
    assert result["total"] == 2 and harness.read("/fleet", attachment="other")["total"] == 0
    radio = harness.read("/fleet/" + NODE)
    assert radio["native_id"] == native and radio["last_heard_at"] is None
    assert [s["source_id"] for s in radio["sources"]] == ["connected-0"]
    assert (
        radio["sources"][0]["state"] == "connected"
        and radio["firmware_reports"][0]["reported_at"] is None
    )
    # Old health rows have no firmware report time. Newly dated session reports
    # supersede earlier claims by that source, even across a firmware upgrade.
    old = now - timedelta(minutes=20)
    fresh = now - timedelta(minutes=1)
    with harness.database.session() as session:
        # Shortly after midnight UTC, this record belongs to yesterday.
        open_days(session, (old.date(),))
        session.add(
            ObservationHistoryRow(
                received_at=old,
                receipt_id=str(uuid4()),
                network_id=NETWORK,
                source_id="connected-0",
                native_sender=SENDER,
                packet_id=3,
                logical_id=str(uuid4()),
                counts_as_traffic=False,
                possible_replay=False,
                notes=[],
                payload={
                    "node_claim": {"native_id": SENDER, "firmware": "2.8.1"},
                    "ingest_class": "map_report",
                },
            )
        )
        health = session.get_one(SourceHealthRow, "connected-0")
        health.payload = {**health.payload, "radio_firmware_reported_at": fresh.isoformat()}
    firmware = harness.read("/fleet/" + NODE)["firmware_reports"]
    assert firmware == [
        {
            "source_id": "connected-0",
            "version": "2.8.3",
            "reported_at": fresh.isoformat().replace("+00:00", "Z"),
        }
    ]
    mc = harness.read("/fleet", protocol="meshcore", search=key.upper())["items"][0]
    assert mc["native_id"] == key and mc["firmware_reports"] == []
    assert "private" not in str(result)
    with harness.database.session() as session:
        health = session.get_one(SourceHealthRow, "connected-0")
        health.payload = {**health.payload, "state": "upstream_unavailable"}
        session.add(source_row())
        session.flush()
        session.add(node_row(NODE, "Renamed Meadow"))
        session.add(
            NodeIdentityRow(
                id=NODE,
                network_id=NETWORK,
                native_id=SENDER,
                identity_state="unverified",
                notes=[],
                metrics=[],
            )
        )
    assert harness.read("/fleet", attachment="bound")["total"] == 2
    offline = harness.read("/fleet/" + NODE)
    assert (
        offline["name"] == "Renamed Meadow"
        and offline["sources"][0]["state"] == "upstream_unavailable"
    )
    with harness.database.session() as session:
        session.get_one(SourceConfigurationRow, "connected-0").generation += 1
        assert session.get(NodeProjection, NODE) is not None
    assert harness.read("/fleet/" + NODE)["sources"] == []


def test_upgrade_preserves_an_existing_verified_radio_without_packets(harness: Harness) -> None:
    from bunnyui.storage.migrations import migrate

    from backend.tests.data.test_migrations import empty_schema

    now = utc_now()
    with empty_schema(harness.database) as (old, _):
        migrate(old, "20261230_28")
        with old.session() as session:
            session.add(NetworkRow(id=NETWORK, name="Fictional Meadow", protocol="meshtastic"))
            session.add(source_row())
            session.flush()
            session.add(
                SourceConfigurationRow(
                    id=SOURCE,
                    kind="direct",
                    network_id=NETWORK,
                    generation=1,
                    revision=1,
                    client_id="fictional-session",
                    settings={
                        "name": "Meadow",
                        "expected_node_id": f"!{SENDER:08x}",
                        "enabled": True,
                        "transport": "serial",
                    },
                )
            )
            session.add(
                SourceGenerationRow(
                    source_id=SOURCE,
                    generation=1,
                    network_id=NETWORK,
                    revision=1,
                    started_at=now - timedelta(hours=1),
                )
            )
            session.add(
                SourceHealthRow(
                    id=SOURCE,
                    generation=1,
                    occurred_at=now,
                    payload={
                        "state": "upstream_unavailable",
                        "radio_node_id": f"!{SENDER:08x}",
                        "radio_verified_at": now.isoformat(),
                    },
                )
            )
            assert session.get(NodeProjection, NODE) is None
        migrate(old)
        with old.session() as session:
            assert session.get_one(NodeProjection, NODE).name == f"!{SENDER:08x}"
            assert session.get_one(NodeIdentityRow, NODE).native_id == SENDER
