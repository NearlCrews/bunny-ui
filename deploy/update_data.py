#!/usr/bin/env python3
"""Fill an installation with fictional data, and prove that an update kept it.

    update_data.py --state DIR --port PORT fill [--count N]     make an owner, settings, and traffic
    update_data.py --state DIR --port PORT sign-in              sign in again after a restore
    update_data.py --state DIR --port PORT send                 leave messages that wait to be sent
    update_data.py --state DIR --port PORT receive [--count N]  leave traffic that waits to be read
    update_data.py --state DIR --port PORT check                sign in, and open the sealed secrets
    update_data.py --state DIR --port PORT sessions             use the sessions and the API key
    update_data.py --state DIR take DIRECTORY                   write every table, and its hash
    update_data.py compare BEFORE AFTER --like stopped          nothing may differ
    update_data.py compare BEFORE AFTER --like returned         only what a running BunnyUI changes
    update_data.py compare BEFORE AFTER --like updated          also what the migrations change
    update_data.py compare BEFORE AFTER --like restored         also what a backup leaves out

It uses only the standard library and Docker, because it also runs on a computer without the
development tools. It works with BunnyUI 0.1.4 and later. All data is fictional.
"""

import argparse
import base64
import csv
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

OWNER = {"username": "test-owner", "password": "a fictional password"}
RADIO = "!0a000001"
# What is sealed, so that the test can open it again.
BROKER_PASSWORD = "fictional broker password"
CHANNEL_KEYS = {"Fictional": bytes(range(16)), "Second": bytes(range(16, 32))}

# Opens every sealed secret as the connectors do, with their private key and their account.
OPEN_SECRETS = """
import json
from bunnyui.runtime.config import Config
from bunnyui.runtime.mqtt_source import channel_keys, connection
from bunnyui.runtime.source_supervisor import secret_opener
from bunnyui.storage.database import Database
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from sqlalchemy import text

config = Config.from_env(role="connectors")
database, opener = Database(config.database_url), secret_opener(config)
with database.session() as session:
    query = text("SELECT id, revision FROM source_configuration WHERE kind = 'mqtt'")
    found = session.execute(query)
    ((source_id, revision),) = found.all()
source = SourceRuntimeRepository(database).load(source_id, revision)
keys = {key.name: key.key.hex() for key in channel_keys(source, opener)}
print(json.dumps({"password": connection(source, opener).password, "keys": keys}))
"""


class Failure(Exception):
    """A broken promise, or a step that did not work."""


class Installation:
    def __init__(self, state: Path, port: int) -> None:
        self.state = state.resolve()
        digest = hashlib.sha256(str(self.state).encode()).hexdigest()
        self.project = f"bunny-ui-{digest[:12]}"
        self.address = f"http://127.0.0.1:{port}"
        # The sign-in of the test lies beside the state directory, not inside it.
        self.notes = self.state.with_name(self.state.name + ".test.json")

    # Docker

    def docker(self, *arguments: str, data: bytes | None = None) -> bytes:
        result = subprocess.run(
            ["docker", *arguments], input=data, capture_output=True, check=False
        )
        if result.returncode:
            raise Failure(f"docker {arguments[0]}: {result.stderr.decode()[-2000:]}")
        return result.stdout

    def container(self, service: str) -> str:
        name = (
            self.docker(
                "ps",
                "--all",
                "--quiet",
                "--filter",
                f"label=com.docker.compose.project={self.project}",
                "--filter",
                f"label=com.docker.compose.service={service}",
                "--filter",
                "label=com.docker.compose.oneoff=False",
            )
            .decode()
            .strip()
        )
        if not name or "\n" in name:
            raise Failure(f"{self.project} has no single container for {service}")
        return name

    def sql(self, statement: str) -> bytes:
        return self.docker(
            "exec",
            "--interactive",
            self.container("database"),
            "psql",
            "-U",
            "bunnyui",
            "-d",
            "bunnyui",
            "--no-psqlrc",
            "-v",
            "ON_ERROR_STOP=1",
            "-AtqX",
            "--file=-",
            data=statement.encode(),
        )

    def value(self, statement: str) -> str:
        return self.sql(statement).decode().strip()

    def records(self, **request: Any) -> dict[str, Any]:
        """Run the other half of this test with the image of the installation."""
        script = (Path(__file__).parent / "update_records.py").read_text()
        image = self.docker(
            "inspect", "--format", "{{.Image}}", self.container("connectors")
        ).decode()
        answer = self.docker(
            "run",
            "--rm",
            "--interactive",
            "--network",
            f"{self.project}_private",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--volume",
            f"{self.state}/secrets:/run/secrets:ro",
            "--entrypoint",
            "python",
            image.strip(),
            "-c",
            script,
            data=json.dumps(request).encode(),
        )
        return json.loads(answer)

    # HTTP

    def call(self, method: str, path: str, body: Any = None, *, cookie: str = "") -> Any:
        answer, _headers = self.request(method, path, body, cookie=cookie)
        return answer

    def request(
        self, method: str, path: str, body: Any = None, *, cookie: str = ""
    ) -> tuple[Any, Any]:
        request = urllib.request.Request(
            f"{self.address}/api/v1{path}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={
                "Origin": self.address,
                "Content-Type": "application/json",
                "Idempotency-Key": str(uuid4()),
                "Cookie": cookie or self.cookie(),
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return (json.loads(raw) if raw else None), response.headers
        except urllib.error.HTTPError as error:
            detail = error.read().decode()[:500]
            raise Failure(f"{method} {path}: {error.code} {detail}") from None
        except OSError as error:
            raise Failure(f"{method} {path}: {error}") from None

    def note(self) -> dict[str, Any]:
        return json.loads(self.notes.read_text()) if self.notes.exists() else {}

    def remember(self, **values: Any) -> None:
        self.notes.write_text(json.dumps(self.note() | values))

    def cookie(self) -> str:
        return str(self.note().get("cookie", ""))


def signed_in(headers: Any) -> str:
    return str(headers["Set-Cookie"]).split(";", 1)[0]


POLICY = {
    "cooldown_seconds": 60,
    "cooldown_scope": "rule",
    "max_responders": 1,
    "max_targets": 1,
    "max_attempts": 1,
    "retry_delay_seconds": 900,
    "priority": 5,
    "allow_mqtt_input": False,
}


def rule(name: str, network: str, **changes: Any) -> dict[str, Any]:
    return {
        "definition": {
            "version": 1,
            "name": name,
            "scope": {"network_id": network, "source_ids": []},
            "trigger": {"kind": "message", "channels": [0]},
            "conditions": {
                "kind": "group",
                "match": "all",
                "items": [
                    {
                        "kind": "compare",
                        "field": "message_text",
                        "operator": "matches",
                        "text": "(?i)^(test|ping)",
                    }
                ],
            },
            "actions": [{"kind": "notify", "title": "Fictional notice", "severity": "info"}],
            "policy": POLICY,
            **changes,
        }
    }


def settle(here: Installation, seconds: int = 300) -> None:
    """Wait until the worker has nothing left to do."""
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if here.value("SELECT count(*) FROM committed_work WHERE processed_at IS NULL") == "0":
            return
        time.sleep(1)
    raise Failure("the worker did not finish")


def cancel_waiting(here: Installation) -> None:
    """End the messages of an earlier step. They would expire after ten minutes, in any step."""
    for command in here.value("SELECT command_id FROM radio_command_text").split():
        here.call("POST", f"/commands/{command}/cancel")
    deadline = time.monotonic() + 120
    while here.value("SELECT count(*) FROM radio_command WHERE NOT outcome_seen") != "0":
        if time.monotonic() > deadline:
            raise Failure("the messages of an earlier step did not end")
        time.sleep(1)


def fill(here: Installation, count: int) -> None:
    token = (here.state / "secrets" / "setup_token").read_text().strip()
    _me, headers = here.request("POST", "/setup", OWNER | {"setup_token": token})
    here.remember(cookie=signed_in(headers))
    network = here.call("POST", "/networks", {"name": "Fictional valley"})["id"]
    for name, key in CHANNEL_KEYS.items():
        body = {"name": name, "key": base64.b64encode(key).decode()}
        here.call("PUT", f"/networks/{network}/channels", body)
    # This one is turned off, and has a sealed password.
    here.call(
        "POST",
        "/mqtt/sources",
        {
            "name": "Fictional broker",
            "network_id": network,
            "hostname": "broker.invalid",
            "topics": ["msh/fictional/#"],
            "credentials": {"username": "fictional", "password": BROKER_PASSWORD},
        },
    )
    # Nothing listens on this port inside the container, so this one tries, and never connects.
    source = here.call(
        "POST",
        "/direct/sources",
        {
            "name": "Fictional radio",
            "network_id": network,
            "transport": "tcp",
            "endpoint": "127.0.0.1",
            "port": 9,
            "expected_node_id": RADIO,
            "enabled": True,
        },
    )["id"]
    here.remember(network=network, source=source)
    # History refuses what is older than 36 hours.
    receive(here, count, nodes=max(20, count // 20), days=1.4)
    here.docker("start", here.container("worker"), here.container("connectors"))
    settle(here)
    configure(here, network)
    settle(here)


def configure(here: Installation, network: str) -> None:
    """Change one thing of each kind that a person can set."""
    for number in range(3):
        here.call("POST", "/rules", rule(f"Fictional rule {number}", network))
    nodes = here.value("SELECT id FROM node_projection ORDER BY id LIMIT 3").split("\n")
    for node in nodes:
        here.call("PUT", f"/nodes/{node}/watched", {"watched": True})
    place = {"longitude": 20.5, "latitude": 10.5}
    here.call("PUT", f"/nodes/{nodes[0]}/position-override", place)
    # Direct messages are not stored from now on, which is not the default.
    here.call("PUT", f"/message-policies/{network}", {"revision": 0, "store_direct": False})
    policy = here.call("GET", "/storage/policy")
    body = {"limit_bytes": 7 * 1024**3, "minimum_free_bytes": 64 * 1024**2}
    here.call("PATCH", "/storage/policy", body | {"revision": policy["revision"]})
    phone = {"name": "Fictional phone", "source_id": here.note()["source"], "port": 4499}
    virtual = here.call("POST", "/virtual-nodes", phone)["id"]
    # None of these contacts an outside service. Without an access key, the name only waits. A key
    # for AI would be checked with its provider, so there is none.
    here.call("POST", "/publications", {"virtual_node_id": virtual, "label": "fictional-phone"})
    here.call("PUT", "/weather/settings", {"revision": 0, "enabled": False})
    here.call("POST", "/weather/sites", {"name": "Fictional hill", **place})
    limits = {"run_limit": 20_000, "day_limit": 30_000, "month_limit": 40_000}
    provider = here.call("GET", "/analysis/provider")["settings"]
    body = {"revision": provider["revision"], "enabled": False, "model": provider["model"]}
    here.call("PUT", "/analysis/provider", body | limits)
    here.call("POST", "/identity-links", {"members": nodes[1:3]})
    for conversation in here.call("GET", "/conversations")["conversations"][:2]:
        read = {
            "sequence": int(
                here.value(
                    "SELECT coalesce(min(sequence), 0) FROM message "
                    f"WHERE conversation_id = '{conversation['id']}'"
                )
            )
        }
        here.call("PUT", f"/conversations/{conversation['id']}/read", read)
    sign_in(here)


def sign_in(here: Installation) -> None:
    """Sign in on two devices, and make an API key. A restore has ended those from before."""
    for name in ("cookie", "second_cookie"):
        _me, headers = here.request("POST", "/auth/login", OWNER)
        here.remember(**{name: signed_in(headers)})
    script = {"name": "Fictional script", "scopes": ["observe:read"]}
    here.remember(api_key=here.call("POST", "/auth/credentials", script)["token"])


def receive(here: Installation, count: int, *, nodes: int = 20, days: float = 0.01) -> None:
    """Leave received traffic that the worker has not seen. Both processes stay stopped."""
    here.docker("stop", here.container("worker"), here.container("connectors"))
    source = here.note()["source"]
    before = here.records(action="connect", source_id=source)
    after = here.records(action="admit", source_id=source, count=count, nodes=nodes, days=days)
    received = after["receipts"] - before["receipts"]
    if received != count:
        raise Failure(f"{received} of {count} packets were received")


def send(here: Installation) -> None:
    """Leave two messages that wait for a radio, which an app accepts for a connected one."""
    source = here.note()["source"]
    here.docker("stop", here.container("connectors"))
    here.docker("start", here.container("worker"))
    cancel_waiting(here)
    here.records(action="connect", source_id=source)
    settle(here)
    # A new installation, and a restored one, does not send before a person allows it.
    control = here.call("GET", "/commands/control")
    epoch = control["epoch"]
    here.call("PUT", "/commands/control", control | {"paused": False})
    channel = here.value("SELECT id FROM conversation WHERE channel = 'Fictional'")
    for number in range(2):
        text = f"Fictional message {number} that waits"
        body = {"source_id": source, "text": text, "epoch": epoch}
        here.call("POST", f"/conversations/{channel}/messages", body)
    waiting = int(here.value("SELECT count(*) FROM radio_command_text"))
    if waiting != 2:
        raise Failure(f"{waiting} messages wait instead of 2")


def check(here: Installation) -> None:
    """Use what only the person and the installation know: a password, a session, and the keys."""
    _me, headers = here.request("POST", "/auth/login", OWNER)
    here.call("GET", "/auth/sessions", cookie=signed_in(headers))
    opened = json.loads(
        here.docker("exec", here.container("connectors"), "python", "-c", OPEN_SECRETS)
    )
    expected = {name: key.hex() for name, key in CHANNEL_KEYS.items()}
    if opened != {"password": BROKER_PASSWORD, "keys": expected}:
        raise Failure("a sealed secret is not the one that was saved")
    print("Signed in with the password, and opened the sealed secrets.")


def sessions(here: Installation) -> None:
    """An update keeps the sessions and the API keys. A restore ends them."""
    for name in ("cookie", "second_cookie"):
        here.call("GET", "/auth/me", cookie=here.note()[name])
    request = urllib.request.Request(
        f"{here.address}/api/v1/auth/me",
        headers={"Authorization": f"Bearer {here.note()['api_key']}"},
    )
    with urllib.request.urlopen(request, timeout=30):
        print("The old sessions and the API key still work.")


# The proof


TABLES = """
SELECT json_agg(item) FROM (
  SELECT c.relname AS name,
    (SELECT json_agg(a.attname ORDER BY a.attnum) FROM pg_attribute a
      WHERE a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped) AS columns,
    (SELECT json_agg(a.attname ORDER BY a.attnum) FROM pg_index i
      JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum = ANY (i.indkey)
      WHERE i.indrelid = c.oid AND i.indisprimary) AS key
  FROM pg_class c
  WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
    AND NOT c.relispartition
  ORDER BY c.relname) AS item;
"""


def take(here: Installation, directory: Path) -> None:
    """Write every table as one file, all from the same moment, with a summary."""
    directory.mkdir(mode=0o700, parents=True)
    tables = json.loads(here.sql(TABLES))
    mark = uuid4().hex
    script = ["BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;"]
    for table in tables:
        columns = ", ".join(f'"{name}"' for name in table["columns"])
        order = ", ".join(f'"{name}"::text COLLATE "C"' for name in table["key"] or ["ctid"])
        script.append(f"\\echo {mark}{table['name']}")
        script.append(
            f'COPY (SELECT {columns} FROM "{table["name"]}" ORDER BY {order}) '
            "TO STDOUT WITH (FORMAT csv, NULL '\\N');"
        )
    script.append("COMMIT;")
    parts = here.sql("\n".join(script) + "\n").split(mark.encode())[1:]
    summary: dict[str, Any] = {}
    for table, part in zip(tables, parts, strict=True):
        name, data = part.split(b"\n", 1)
        assert name.decode() == table["name"]
        (directory / f"{table['name']}.csv").write_bytes(data)
        summary[table["name"]] = {
            "rows": sum(1 for _ in rows(data)),
            "sha256": hashlib.sha256(data).hexdigest(),
            "columns": table["columns"],
            "key": table["key"] or [],
        }
    (directory / "summary.json").write_text(json.dumps(summary, indent=1))
    # The form of the database, with its owners and rights, and the files that hold the keys.
    form = here.docker(
        "exec",
        here.container("database"),
        "pg_dump",
        "-U",
        "bunnyui",
        "-d",
        "bunnyui",
        "--schema-only",
        "--schema=public",
    ).decode()
    lines = [line for line in form.splitlines() if not line.startswith("\\")]
    (directory / "form.sql").write_text("\n".join(lines) + "\n")
    secrets = sorted((here.state / "secrets").iterdir())
    (directory / "secrets.txt").write_text(
        "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()} {f.name}\n" for f in secrets)
    )
    total = sum(item["rows"] for item in summary.values())
    print(f"Wrote {total} rows of {len(summary)} tables to {directory}")


def rows(data: bytes) -> Any:
    csv.field_size_limit(2**31 - 1)
    return csv.reader(io.StringIO(data.decode(), newline=""))


@dataclass(frozen=True)
class Allowed:
    """How a table may differ, and why. Everything else is a loss."""

    why: str
    # Any change of the table is normal.
    anything: bool = False
    # Rows may be new, or may be gone. None of the rows that stayed may differ.
    more: bool = False
    fewer: bool = False
    # These columns may have another value.
    columns: frozenset[str] = frozenset()
    # These times may only be later than before, or new.
    later: frozenset[str] = frozenset()


def allowed(why: str, *columns: str, later: str = "", **kinds: bool) -> Allowed:
    return Allowed(why, columns=frozenset(columns), later=frozenset(later.split()), **kinds)


# What BunnyUI changes by itself within minutes, without a person and without a radio. Measured on
# an installation that nobody touched.
ALONE: dict[str, Allowed] = {
    "auth_rate": allowed("sign-in attempts are counted", anything=True),
    "auth_audit": allowed("each sign-in is written down", more=True),
    "auth_session": allowed(
        "a sign-in makes one, and use moves its time", later="last_seen_at", more=True
    ),
    "auth_credential": allowed("use moves its time", later="last_used_at"),
    "committed_work": allowed("the connectors report their state", "processed_at", more=True),
    "maintenance_state": allowed(
        "the limits follow the clock", "late_floor", "settled_floor", "seeded_through"
    ),
    "maintenance_task": allowed("the worker keeps the time", anything=True),
    # Its first look makes the row, which can be after the first copy of the data.
    "publication_status": allowed(
        "the publisher looks at the name", "tailnet", "tailnet_at", more=True
    ),
    "rollup_bucket": allowed("summaries are computed again", anything=True),
    "rollup_coverage": allowed("summaries are computed again", anything=True),
    "rule": allowed(
        "an enabled rule is looked at", "checked_at", "collecting_since", "window_at", "window_runs"
    ),
    "rule_attempt": allowed("a rule ran", more=True),
    "rule_notification": allowed("a rule ran", "count", later="latest_at", more=True),
    "rule_run": allowed("a rule ran", more=True),
    "rule_runtime": allowed("the worker keeps the time", "seen_at", "ticked_at"),
    "rule_subject": allowed("a rule ran", "reported", "status", "since", more=True),
    "runtime_state": allowed(
        "a counter of changes", "sequence", "messages_sequence", "retained_from"
    ),
    "source_configuration": allowed("each attempt to connect is counted", "generation"),
    "source_coverage": allowed("time without a connection", "until", more=True),
    "source_generation": allowed("each attempt to connect is counted", more=True),
    "source_health_projection": allowed("the state of a connection", anything=True),
    "storage_pressure": allowed("the space is measured", anything=True),
    "storage_sample": allowed("the space is measured", anything=True),
    "source_request": allowed("a press of a button is remembered", more=True),
    "ui_event": allowed("open pages are told about changes, for one hour", more=True, fewer=True),
}
# Traffic that waited for the worker is read after the start. It adds to these, and removes nothing.
WAITING: dict[str, Allowed] = {
    name: allowed("traffic that waited was read", more=True)
    for name in (
        "link_fact",
        "logical_packet",
        "message_text",
        "neighbor_pair",
        "observation_history",
        "packet_fact",
        "packet_key",
        "position_candidate",
        "reception_fact",
        "telemetry_fact",
    )
} | {
    "conversation": allowed("traffic that waited was read", later="latest_at"),
    "ingestion_receipt": allowed("traffic that waited was read", "projected_at", "drop_reason"),
    "message": allowed("traffic that waited was read", more=True),
    # `texts` checks that each of these is in message_text afterward.
    "message_input": allowed("traffic that waited was read", fewer=True),
    "node_heard": allowed("traffic that waited was read", later="heard_at", more=True),
    "node_identity_projection": allowed(
        "traffic that waited was read", "metadata_at", "metrics", "native_metadata_at", more=True
    ),
    "node_projection": allowed("traffic that waited was read", later="last_heard_at", more=True),
    "rollup_active_node": allowed("traffic that waited was read", "nodes", more=True),
    "rollup_packet": allowed("traffic that waited was read", "packets", more=True),
    "rollup_reception": allowed("traffic that waited was read", "receptions", more=True),
    "rollup_signal": allowed(
        "traffic that waited was read",
        "samples",
        "snr_count",
        "snr_sum",
        "snr_min",
        "snr_max",
        "snr_bins",
        "rssi_count",
        "rssi_sum",
        "rssi_min",
        "rssi_max",
        "rssi_bins",
        more=True,
    ),
    "rollup_telemetry": allowed(
        "traffic that waited was read", "samples", "value_sum", "value_min", "value_max", more=True
    ),
    "source_projection": allowed("the state of a connection", "state"),
}
RUNNING = ALONE | WAITING
# What the migrations of 0.1.5 to 0.1.7 change, from backend/migrations/versions.
MIGRATED: dict[str, Allowed] = {
    "alembic_version": allowed("the number of the schema", anything=True),
    "evidence_state": allowed("the number of the rules for evidence", "version"),
    "conversation": allowed(
        "33 leaves reactions out of the time, and 34 saves channel text", "store_text", "latest_at"
    ),
    "message": allowed("33 does not count reactions as unread", "counts_as_unread", more=True),
    # These say that nothing was read, as no row does.
    "message_read": allowed("37 adds a row for each account and conversation", more=True),
}
# A person who restores a backup signs in again, and text that waited to be sent is not in it.
RESTORED: dict[str, Allowed] = {
    name: allowed("a backup leaves it out, or a restore ends it", anything=True)
    for name in (
        "auth_credential",
        "auth_credential_issue",
        "auth_session",
        "command_control",
        "message_input",
        "publication_status",
        "radio_check",
        "radio_command",
        "radio_command_text",
        "rule_message_input",
        "rule_runtime",
        "runtime_state",
        "ui_event",
        "virtual_node_status",
        "web_name_status",
    )
}
# What is compared, and whether the form of the database must be the same too.
MODES: dict[str, tuple[dict[str, Allowed], bool]] = {
    "stopped": ({}, True),
    "returned": (RUNNING, True),
    "restored": (RUNNING | RESTORED, True),
    "updated": (RUNNING | MIGRATED, False),
}


def load(
    directory: Path, name: str, has: list[str], columns: list[str], key: list[str]
) -> dict[Any, list[str]]:
    """Read these columns of the ones a table has, by its key. Without one, the row is the key."""
    places = [has.index(column) for column in columns]
    keys = [has.index(column) for column in key or columns]
    found: dict[Any, list[str]] = {}
    for row in rows((directory / f"{name}.csv").read_bytes()):
        found[tuple(row[place] for place in keys)] = [row[place] for place in places]
    return found


def texts(directory: Path, summary: dict[str, Any], names: tuple[str, ...]) -> Counter[str]:
    """Count every text of a message in these tables."""
    found: Counter[str] = Counter()
    for name in names:
        place = summary[name]["columns"].index("body")
        for row in rows((directory / f"{name}.csv").read_bytes()):
            if row[place] != "\\N":
                found[row[place]] += 1
    return found


def same_form(directory: Path) -> list[str]:
    """Leave out what a restored dump writes in another way, and what means the same.

    PostgreSQL moves the casts of a list into its items, and drops brackets that change nothing.
    The owner of the database then owns the schema by name.
    """
    lines: list[str] = []
    for line in (directory / "form.sql").read_text().splitlines():
        if line and not line.startswith(
            ("--", "ALTER SCHEMA public OWNER", "COMMENT ON SCHEMA public")
        ):
            lines.append(re.sub(r"::(text|character varying)(\[\])?|[()\s]", "", line))
    return lines


def compare(
    before: Path, after: Path, rules: dict[str, Allowed], *, form: bool, restored: bool
) -> None:
    """Report every difference that no rule explains."""
    old = json.loads((before / "summary.json").read_text())
    new = json.loads((after / "summary.json").read_text())
    lost: list[str] = []
    explained: list[str] = []
    for name, table in old.items():
        if name not in new:
            lost.append(f"{name}: the table is gone, with {table['rows']} rows")
            continue
        rule = rules.get(name, Allowed("nothing may differ"))
        gone = [column for column in table["columns"] if column not in new[name]["columns"]]
        if gone:
            lost.append(f"{name}: the columns {gone} are gone")
        if table["sha256"] == new[name]["sha256"]:
            continue
        columns = [column for column in table["columns"] if column not in gone]
        first = load(before, name, table["columns"], columns, table["key"])
        second = load(after, name, new[name]["columns"], columns, table["key"])
        missing, added = first.keys() - second.keys(), second.keys() - first.keys()
        changed: Counter[str] = Counter()
        wrong: Counter[str] = Counter()
        for key in first.keys() & second.keys():
            for column, one, two in zip(columns, first[key], second[key], strict=True):
                if one == two:
                    continue
                changed[column] += 1
                # All times are in UTC and in one format, so their text has their order.
                later = column in rule.later and two != "\\N" and (one == "\\N" or one < two)
                wrong[column] += column not in rule.columns and not later
        text = f"{name}: {len(first)} rows before, {len(second)} after"
        text += f", {len(missing)} gone" if missing else ""
        text += f", {len(added)} new" if added else ""
        text += f", changed {dict(changed)}" if changed else ""
        broken = (
            wrong.total() > 0 or bool(missing and not rule.fewer) or bool(added and not rule.more)
        )
        if broken and not rule.anything:
            lost.append(text)
        elif missing or added or changed:
            explained.append(f"{text} ({rule.why})")
    # A text on its way may have arrived. A backup holds only those that had.
    both = ("message_text", "message_input")
    sent = both[:1] if restored else both
    missing_texts = texts(before, old, sent) - texts(after, new, both)
    if missing_texts:
        lost.append(f"{missing_texts.total()} texts of messages are gone")
    if (before / "secrets.txt").read_text() != (after / "secrets.txt").read_text():
        lost.append("the files of the keys differ")
    if form and same_form(before) != same_form(after):
        lost.append("the form of the database, its owners, or its rights differ")
    for line in explained:
        print(f"  expected  {line}")
    for line in lost:
        print(f"  LOST      {line}")
    if lost:
        raise Failure(f"{len(lost)} differences have no reason")
    print(f"Kept: {sum(item['rows'] for item in old.values())} rows of {len(old)} tables.")


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--state", type=Path)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("command")
    parser.add_argument("paths", nargs="*", type=Path)
    parser.add_argument("--count", type=int, default=2000)
    parser.add_argument("--like", choices=MODES, default="stopped")
    options = parser.parse_args()
    here = Installation(options.state or Path(), options.port)
    match options.command:
        case "fill":
            fill(here, options.count)
        case "sign-in":
            sign_in(here)
        case "send":
            send(here)
        case "receive":
            receive(here, options.count)
        case "check":
            check(here)
        case "sessions":
            sessions(here)
        case "take":
            take(here, options.paths[0])
        case "compare":
            rules, form = MODES[options.like]
            before, after = options.paths
            compare(before, after, rules, form=form, restored=options.like == "restored")
        case _:
            parser.error("unknown command")


if __name__ == "__main__":
    try:
        main()
    except Failure as failure:
        print(failure, file=sys.stderr)
        raise SystemExit(1) from None
