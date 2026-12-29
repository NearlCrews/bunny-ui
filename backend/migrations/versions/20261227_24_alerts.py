"""Add the default alerts, switched off, and the connection that a notice is about."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid7

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "20261227_24"
down_revision = "20261227_23"
branch_labels = None
depends_on = None

MAX_RULES = 100


def _flag(field: str) -> dict[str, Any]:
    empty = ("text", "number", "metric", "max_age_seconds", "start", "end", "timezone")
    return {
        "kind": "compare",
        "field": field,
        "operator": "is",
        "flag": True,
        "node_ids": [],
        **dict.fromkeys(empty),
    }


def _alert(kind: str, network_id: str, radio: bool) -> dict[str, Any]:
    """Describe a default alert as this release defines it. Later releases can differ."""
    own, watched = _flag("node_own"), _flag("node_watched")
    name, title, match, items, trigger = {
        "battery": (
            "A battery runs low",
            "Battery is low",
            "any",
            [own, watched],
            {
                "kind": "threshold",
                "metric": "battery_level",
                "direction": "below",
                "value": 0.2,
                "clear_value": 0.3,
            },
        ),
        "quiet": (
            "A radio goes quiet",
            "Not heard for 6 hours",
            "all",
            [watched, {"kind": "not", "item": own}],
            {"kind": "freshness", "change": "silent", "after_seconds": 21600},
        ),
        "connection": (
            "Your radio disconnects" if radio else "A connection is lost",
            "Disconnected",
            "all",
            [],
            {"kind": "source_health", "change": "stopped", "for_seconds": 600},
        ),
    }[kind]
    return {
        "version": 1,
        "name": name,
        "scope": {"network_id": network_id, "source_ids": []},
        "trigger": trigger,
        "conditions": {"kind": "group", "match": match, "items": items},
        "actions": [{"kind": "notify", "title": title, "severity": "warning"}],
        "policy": {
            "cooldown_seconds": 0,
            "cooldown_scope": "rule",
            "max_responders": 1,
            "max_targets": 1,
            "max_attempts": 1,
            "retry_delay_seconds": 900,
            "priority": 5,
            "allow_mqtt_input": True,
        },
    }


def _add_alerts() -> None:
    bind = op.get_bind()
    networks = bind.execute(
        sa.text(
            "SELECT n.id, n.protocol, bool_or(s.kind <> 'mqtt') AS radio "
            "FROM network_config AS n JOIN source_configuration AS s ON s.network_id = n.id "
            "GROUP BY n.id, n.protocol ORDER BY n.id"
        )
    ).all()
    free = MAX_RULES - bind.execute(sa.text("SELECT count(*) FROM rule")).scalar_one()
    now, added = datetime.now(UTC), False
    for network in networks:
        meshtastic = network.protocol == "meshtastic"
        kinds = ("battery", "quiet", "connection") if meshtastic else ("connection",)
        if len(kinds) > free:
            continue
        free -= len(kinds)
        added = True
        for kind in kinds:
            bind.execute(
                sa.text(
                    "INSERT INTO rule (id, revision, origin, alert, draft, status, "
                    "latest_version, reads_text, unmatched, window_runs, created_at, updated_at, "
                    "updated_by) "
                    "VALUES (:id, 1, 'template', :alert, CAST(:draft AS jsonb), 'disabled', "
                    "0, false, 0, 0, :now, :now, 'system')"
                ),
                {
                    "id": str(uuid7()),
                    "alert": kind,
                    "draft": json.dumps(_alert(kind, network.id, network.radio)),
                    "now": now,
                },
            )
    # Nobody chose these alerts, so they start switched off, with one offer to turn them on.
    if added:
        bind.execute(sa.text("UPDATE rule_runtime SET alerts_offer = true"))


def upgrade() -> None:
    op.add_column("rule", sa.Column("alert", sa.String(20)))
    op.add_column("rule_notification", sa.Column("source_id", sa.String(120)))
    op.add_column("rule_notification", sa.Column("source_name", sa.String(120)))
    op.add_column(
        "rule_runtime",
        sa.Column("alerts_off", JSONB(), nullable=False, server_default=sa.text("'[]'")),
    )
    op.add_column(
        "rule_runtime",
        sa.Column("alerts_offer", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column(
        "rule_subject",
        sa.Column("summarized", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    _add_alerts()
    op.alter_column("rule_subject", "summarized", server_default=None)
    op.alter_column("rule_runtime", "alerts_off", server_default=None)
    op.alter_column("rule_runtime", "alerts_offer", server_default=None)


def downgrade() -> None:
    # No writer can add an alert between the check and the change.
    op.execute("LOCK TABLE rule, rule_version, rule_notification IN ACCESS EXCLUSIVE MODE")
    # An alert that nobody used or changed holds no choice of a person.
    op.execute(
        "DELETE FROM rule WHERE alert IS NOT NULL AND status = 'disabled' "
        "AND latest_version = 0 AND revision = 1"
    )
    # The earlier release cannot tell a used alert from another rule, so a later upgrade would
    # add the same alert again.
    if op.get_bind().scalar(
        sa.text(
            "SELECT EXISTS (SELECT 1 FROM rule WHERE alert IS NOT NULL "
            "OR draft::text LIKE '%\"node_own\"%') "
            "OR EXISTS (SELECT 1 FROM rule_version WHERE definition::text LIKE '%\"node_own\"%')"
        )
    ):
        raise RuntimeError(
            "alerts that were used, or rules about your own radios, prevent this downgrade; "
            "delete them, or restore a backup"
        )
    op.drop_column("rule_subject", "summarized")
    op.drop_column("rule_runtime", "alerts_offer")
    op.drop_column("rule_runtime", "alerts_off")
    op.drop_column("rule_notification", "source_name")
    op.drop_column("rule_notification", "source_id")
    op.drop_column("rule", "alert")
