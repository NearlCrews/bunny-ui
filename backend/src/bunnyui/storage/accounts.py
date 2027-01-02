"""Give each process its own database account, and only the rights that its work needs.

`RIGHTS` is the whole list. Applying it first removes every right that these accounts have, so
a right that leaves the list also leaves an existing database. A table without an entry here
fails a test. Only the migration account owns the schema, and no running process signs in as it.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import cast

from psycopg import Connection as PostgresConnection
from sqlalchemy import text
from sqlalchemy.engine import Connection

# The worker creates, detaches, and drops the daily partitions, which PostgreSQL allows only to
# their owner. It refuses a concurrent detach inside a function, so no narrower path exists.
PARTITIONED = "observation_history"
_PARTITION = re.compile(rf"{PARTITIONED}_\d{{8}}")


class Account(StrEnum):
    APP = "bunnyui_app"
    WORKER = "bunnyui_worker"
    CONNECTORS = "bunnyui_connectors"


@dataclass(frozen=True)
class Right:
    """What one account can do with one table.

    `updates` limits an update to these columns. A process that only locks a row needs the
    right to update something, so it receives one column whose change would do no harm: an `id`
    that a constraint fixes at 1, or a revision, whose change only makes someone try again.
    """

    operations: str
    updates: tuple[str, ...] = ()
    hidden: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.operations or set(self.operations) - set("SIUD"):
            raise ValueError("operations are S, I, U, and D")
        if self.updates and "U" in self.operations:
            raise ValueError("an account updates either a whole table or some columns")

    @classmethod
    def read(cls, text: str) -> Right:
        """Read letters for the operations, `+column` for updates, and `-column` for hidden."""
        operations, *columns = text.split()
        return cls(
            operations,
            tuple(column[1:] for column in columns if column[0] == "+"),
            tuple(column[1:] for column in columns if column[0] == "-"),
        )


_WORDS = {"S": "SELECT", "I": "INSERT", "U": "UPDATE", "D": "DELETE"}


def _rights(app: str, worker: str, connectors: str) -> dict[Account, Right]:
    return {
        account: Right.read(text)
        for account, text in zip(Account, (app, worker, connectors), strict=True)
        if text
    }


# Each line names a table, and what the app, the worker, and the connectors can do with it.
RIGHTS: Mapping[str, Mapping[Account, Right]] = {
    "alembic_version": _rights("S", "S", "S"),
    # The connectors send stored requests. They see no question as it was typed, and no evidence,
    # and cannot change what leaves or its highest cost. The worker only removes what expired.
    "analysis_run": _rights(
        "SIUD",
        "SD -question -asked -scope -evidence -answer -problems",
        "S +state +code +finished_at -question -asked -scope -evidence -answer -problems",
    ),
    "analysis_settings": _rights(
        "SIU -secret_ciphertext", "", "S +key_state +key_details +key_checked_at"
    ),
    "analysis_spend": _rights("SIU", "SD", "S +cost +settled_at"),
    "analysis_thread": _rights("SIUD", "SD -aliases", ""),
    "analysis_turn": _rights(
        "SIUD",
        "",
        "S +state +sent_at +answered_at +reply +input_tokens +output_tokens +served_by "
        "+generation_id +code +cost",
    ),
    "auth_audit": _rights("SI", "SD -actor_id -action -target_id -result", "I"),
    "auth_credential": _rights("SIU", "", ""),
    "auth_credential_issue": _rights("SID", "", ""),
    "auth_owner": _rights("SIU", "", ""),
    "auth_rate": _rights("SIUD", "", ""),
    "auth_session": _rights("SIU", "", ""),
    "cached_receipt": _rights("", "SIUD", ""),
    "cached_snapshot": _rights("", "", ""),
    "channel_config": _rights("SIU -secret_ciphertext", "S -secret_ciphertext", "S"),
    "command_control": _rights("SIU", "", ""),
    "command_radio_pacing": _rights("SI +last_traceroute_at", "SI +last_traceroute_at", "SIU"),
    "command_target_pacing": _rights("S", "S", "SIU"),
    "committed_work": _rights("SIU", "SIUD", "SI"),
    "conversation": _rights("SIU", "SIUD", "SIU"),
    "decoded_packet": _rights("", "SD", "SI"),
    "decoding_job": _rights("SIU", "SD", "SU"),
    "evidence_state": _rights("S", "S", "S"),
    "identity_key_history": _rights("SI", "I", ""),
    "identity_link_group": _rights("SIU", "", ""),
    "identity_link_member": _rights("SI", "", ""),
    "identity_trust": _rights("SIU", "SIU", ""),
    "ingestion_receipt": _rights("", "SUD", "SI"),
    "link_fact": _rights("S", "SIUD", ""),
    "link_projection": _rights("S", "SIU", ""),
    "logical_packet": _rights("", "SIUD", ""),
    "maintenance_state": _rights("S", "SU", ""),
    "maintenance_task": _rights("S", "SIU", ""),
    "message": _rights("SIU", "SIUD", "SIU"),
    "message_input": _rights("SU", "SD +created_at", "I"),
    "message_policy": _rights("SIU", "SI +revision", "SI +revision"),
    "message_read": _rights("SIU", "", ""),
    "message_retention": _rights("SU", "S +id", "S +id"),
    "message_text": _rights("SID", "SIUD -body", "SIUD -body"),
    "neighbor_pair": _rights("", "SI", ""),
    "network_config": _rights("SI", "", "S"),
    "node_heard": _rights("S", "SIU", ""),
    # FOR SHARE protects a direct message through dispatch. The identity constraint
    # fixes the protocol for a given native ID or native key.
    "node_identity_projection": _rights("SU", "SIU", "S +protocol"),
    "node_metadata_baseline": _rights("", "SIU", ""),
    "node_name": _rights("S", "SIUD", ""),
    "node_projection": _rights("S +watched", "SIU", ""),
    "observation_history": _rights("S", "", "S"),
    "owner_enrollment": _rights("SIU", "", "S"),
    "owner_management_actor": _rights("S", "", "S"),
    "packet_fact": _rights("S", "SIUD", ""),
    "packet_key": _rights("", "SIUD", ""),
    "partition_retirement": _rights("", "SIU", ""),
    "position_candidate": _rights("S", "SIUD", ""),
    "position_override_removal": _rights("S", "I", ""),
    "publication": _rights("SIU", "", "SD +device_id +device_revision +key_revision +last_app_at"),
    "publication_status": _rights("S", "", "SIU"),
    # The app stores a Bluetooth code that it cannot read again. The connectors remove it.
    "radio_check": _rights(
        "SIU -secret_ciphertext",
        "",
        "SD +state +code +node_id +name +firmware +source_id +claimed_by +secret_key_id "
        "+secret_ciphertext",
    ),
    "radio_command": _rights("SIU", "SIUD", "SIU"),
    "radio_command_text": _rights("SID", "SID", "SD"),
    "reception_fact": _rights("S", "SIUD", ""),
    "replay_link": _rights("", "SIU", ""),
    "replay_packet": _rights("", "SIU", ""),
    "replay_position": _rights("S", "SIU", ""),
    "replay_reception": _rights("", "SIU", ""),
    "replay_settings": _rights("S", "SIU", ""),
    "rollup_active_node": _rights("S", "SID", ""),
    "rollup_bucket": _rights("S", "SIU", ""),
    "rollup_coverage": _rights("S", "SID", ""),
    "rollup_packet": _rights("S", "SID", ""),
    "rollup_reception": _rights("S", "SID", ""),
    "rollup_signal": _rights("S", "SID", ""),
    "rollup_suppressed_reception": _rights("", "SID", ""),
    "rollup_suppressed_signal": _rights("", "SID", ""),
    "rollup_suppressed_telemetry": _rights("", "SID", ""),
    "rollup_telemetry": _rights("S", "SID", ""),
    "rule": _rights("SIUD", "SU", "S"),
    "rule_attempt": _rights("SU", "SIUD", ""),
    "rule_cooldown": _rights("S", "SIUD", ""),
    "rule_message_input": _rights("", "SD", "SID +channel_index"),
    "rule_notification": _rights("SU", "SIUD", ""),
    "rule_run": _rights("S", "SIUD", ""),
    "rule_runtime": _rights("SU", "SU", "S"),
    "rule_signal": _rights("", "SIUD", ""),
    "rule_subject": _rights("SD", "SIUD", ""),
    "rule_version": _rights("SI", "S", ""),
    "runtime_state": _rights("S +transmissions_paused", "SU", "S +id"),
    "source_check": _rights("SID", "SU", "S +claimed_by"),
    "source_configuration": _rights(
        "SIUD -secret_ciphertext", "S +revision -secret_ciphertext", "SU"
    ),
    "source_coverage": _rights("S", "SIUD", ""),
    "source_generation": _rights("S", "SD", "SI"),
    "source_health_projection": _rights("S", "SIUD", "S"),
    "source_projection": _rights("S", "SIU", ""),
    "source_settings_history": _rights("S", "SID", ""),
    "source_request": _rights("SID", "SD", "SID"),
    "storage_policy": _rights("SU", "S +id", "S"),
    "storage_pressure": _rights("S +policy_revision +stage +changed_at", "SIU", "S"),
    "storage_sample": _rights("S", "SIUD", ""),
    "storage_transition": _rights("I", "SIUD", ""),
    "summary_message": _rights("SI", "", ""),
    "summary_schedule": _rights("SIUD", "", ""),
    "summary_settings": _rights("S +month_limit", "", "S"),
    "summary_sharing": _rights("SIU", "", ""),
    "summary_run": _rights(
        "SIUD",
        "",
        "S +state +code -result -sequences",
    ),
    "summary_request": _rights("SIUD", "", "S +state +cost +code +reply +sent_at"),
    "tailscale_access": _rights("SIU -secret_ciphertext", "", "S +state +expires_at +checked_at"),
    "telemetry_fact": _rights("S", "SIUD", ""),
    "traceroute_receipt": _rights("S", "", ""),
    "ui_event": _rights("S", "SID", ""),
    "update_settings": _rights("SU", "", ""),
    "virtual_node": _rights("SIUD", "", "S +revision"),
    "virtual_node_status": _rights("S", "", "SIU"),
    # The connectors ask for the weather of the sites, and add what they receive.
    "weather_attempt": _rights("", "", "SIU"),
    "weather_batch": _rights("S", "SD", "SI"),
    "weather_settings": _rights("SIU", "", "S +quiet_until"),
    "weather_site": _rights("SIUD", "", "S +checked_at +code"),
    "web_name": _rights("SIU", "", "SD +revision"),
    "web_name_status": _rights("SIU", "", "SIU"),
    "work_quarantine": _rights("S", "SID", ""),
}


def apply_accounts(connection: Connection, passwords: Mapping[Account, str] | None = None) -> None:
    """Create the accounts, and replace every right that they have with `RIGHTS`.

    The caller holds the migration lock and a transaction. An account cannot sign in before it
    has a password. The server receives only the password's verifier, so no statement, log, or
    activity view contains the password.
    """
    known = set(
        connection.scalars(
            text("SELECT rolname FROM pg_roles WHERE rolname = ANY(:names)"),
            {"names": [account.value for account in Account]},
        )
    )
    schema = str(connection.scalar(text("SELECT quote_ident(current_schema())")))
    database = str(connection.scalar(text("SELECT quote_ident(current_database())")))
    tables = connection.scalars(
        text(
            "SELECT relname FROM pg_class WHERE relnamespace = to_regnamespace(:schema) "
            "AND relkind IN ('r', 'p')"
        ),
        {"schema": schema},
    )
    owned = [PARTITIONED, *sorted(filter(_PARTITION.fullmatch, tables))]
    accounts = ", ".join(account.value for account in Account)
    statements = [f"CREATE ROLE {account}" for account in Account if account.value not in known]
    statements += [
        f"ALTER ROLE {account} NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION "
        "NOBYPASSRLS"
        for account in Account
    ]
    statements += [f"ALTER TABLE {schema}.{table} OWNER TO {Account.WORKER}" for table in owned]
    statements += [
        f"REVOKE ALL ON {target} FROM PUBLIC, {accounts}"
        for target in (
            f"DATABASE {database}",
            f"SCHEMA {schema}",
            f"ALL TABLES IN SCHEMA {schema}",
            f"ALL SEQUENCES IN SCHEMA {schema}",
            # Only triggers use the functions, and a trigger needs no right to do that.
            f"ALL FUNCTIONS IN SCHEMA {schema}",
        )
    ]
    statements += [
        f"GRANT CONNECT ON DATABASE {database} TO {accounts}",
        f"GRANT USAGE ON SCHEMA {schema} TO {accounts}",
        # A new partition is a new table. The worker still cannot change a table of another owner.
        f"GRANT CREATE ON SCHEMA {schema} TO {Account.WORKER}",
        # The storage limit counts the write-ahead log.
        f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_ls_waldir() TO {Account.WORKER}",
        *(f"GRANT ALL ON TABLE {schema}.{table} TO {Account.WORKER}" for table in owned),
    ]
    for table, rights in RIGHTS.items():
        columns = _columns(connection, schema, table)
        for account, right in rights.items():
            statements += _grants(f"{schema}.{table}", columns, account, right)
    connection.exec_driver_sql(";\n".join(statements))
    for account, password in (passwords or {}).items():
        _set_password(connection, account, password)


def _columns(connection: Connection, schema: str, table: str) -> tuple[str, ...]:
    rows = connection.scalars(
        text(
            "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:name) "
            "AND attnum > 0 AND NOT attisdropped ORDER BY attnum"
        ),
        {"name": f"{schema}.{table}"},
    )
    return tuple(str(row) for row in rows)


def _grants(name: str, columns: tuple[str, ...], account: Account, right: Right) -> list[str]:
    if {*right.hidden, *right.updates}.difference(columns):
        raise ValueError(f"the rights on {name} name an unknown column")
    whole = [_WORDS[letter] for letter in right.operations if letter != "S" or not right.hidden]
    if right.hidden and "S" in right.operations:
        readable = ", ".join(column for column in columns if column not in right.hidden)
        whole.append(f"SELECT ({readable})")
    if right.updates:
        whole.append(f"UPDATE ({', '.join(right.updates)})")
    return [f"GRANT {', '.join(whole)} ON TABLE {name} TO {account}"]


def _set_password(connection: Connection, account: Account, password: str) -> None:
    driver = cast(PostgresConnection, connection.connection.driver_connection)
    verifier = driver.pgconn.encrypt_password(
        password.encode(), account.value.encode(), b"scram-sha-256"
    ).decode("ascii")
    if not re.fullmatch(r"SCRAM-SHA-256\$[0-9]+:[A-Za-z0-9+/=]+\$[A-Za-z0-9+/=:]+", verifier):
        raise RuntimeError("the database account password could not be prepared")
    connection.exec_driver_sql(f"ALTER ROLE {account} LOGIN PASSWORD '{verifier}'")
