"""Give each part of a process the database account that its process has in a deployment.

A test prepares and inspects data through the owner. The code under test then connects as the
app, the worker, or the connectors, so a missing right fails here and not in a deployment.
"""

import inspect
import sys
from collections.abc import Callable, Generator, Iterable
from contextlib import contextmanager, suppress
from copy import copy
from datetime import date
from functools import wraps
from typing import Any

import pytest
from bunnyui.runtime import (
    analysis_maintenance,
    maintenance,
    message_worker,
    rule_worker,
    storage_maintenance,
)
from bunnyui.runtime.command_maintenance import CommandMaintenance
from bunnyui.runtime.decoding_worker import DecodingWorker
from bunnyui.runtime.direct_source import DirectCollector
from bunnyui.runtime.meshcore_source import MeshCoreCollector
from bunnyui.runtime.mqtt_source import SourceCollector
from bunnyui.runtime.publication_keeper import PublicationKeeper
from bunnyui.runtime.radio_check import RadioCheckKeeper
from bunnyui.runtime.source_supervisor import SourceSupervisor
from bunnyui.runtime.storage_maintenance import StorageMaintenance
from bunnyui.runtime.virtual_node_process import VirtualNodeKeeper
from bunnyui.storage import history, identities, messages, rules
from bunnyui.storage import projector as projection
from bunnyui.storage.accounts import Account
from bunnyui.storage.analysis_runs import PostgresAnalysisRepository
from bunnyui.storage.analytics import PostgresAnalyticsRepository
from bunnyui.storage.auth import PostgresAuthRepository
from bunnyui.storage.command_routes import PostgresCommandRoutes
from bunnyui.storage.commands import PostgresCommandRepository
from bunnyui.storage.database import Database
from bunnyui.storage.decoding import PostgresDecodingRepository
from bunnyui.storage.fleet import PostgresFleetRepository
from bunnyui.storage.history import PostgresHistoryRepository
from bunnyui.storage.identities import PostgresIdentityRepository
from bunnyui.storage.ingestion import PostgresIngestionRepository, ensure_ingestion_partitions
from bunnyui.storage.messages import PostgresMessageRepository
from bunnyui.storage.model_requests import PostgresModelRequests
from bunnyui.storage.movements import PostgresMovementRepository
from bunnyui.storage.observations import PostgresObservationRepository
from bunnyui.storage.owner_management import PostgresOwnerManagement
from bunnyui.storage.projector import Projector
from bunnyui.storage.publications import PostgresPublicationRepository
from bunnyui.storage.radio_setup import PostgresRadioChecks, PostgresRadioSetup
from bunnyui.storage.rule_engine import RuleEngine
from bunnyui.storage.rules import PostgresRuleRepository
from bunnyui.storage.source_runtime import SourceRuntimeRepository
from bunnyui.storage.sources import PostgresSourceRepository
from bunnyui.storage.updates import PostgresUpdateRepository
from bunnyui.storage.virtual_nodes import PostgresVirtualNodeRepository
from bunnyui.storage.weather import PostgresWeatherFeed, PostgresWeatherRepository
from bunnyui.storage.web_name import PostgresWebNameRepository
from bunnyui.storage.workspace_pages import PostgresWorkspacePageRepository
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

OWNER = "bunnyui"
# Fixture roles exist in every test database of one server, so they share these passwords.
PASSWORDS = {account: f"fixture-only-{account.value}" for account in Account}
# A class that several processes use has the account of the app here. Inside another process it
# receives that process's connection, which is not the owner's and therefore stays. A method that
# only another process calls uses that process's account, also when a test calls it directly.
COMPONENTS: dict[Account, tuple[type, ...]] = {
    Account.APP: (
        PostgresAnalysisRepository,
        PostgresAnalyticsRepository,
        PostgresAuthRepository,
        PostgresCommandRepository,
        PostgresCommandRoutes,
        PostgresDecodingRepository,
        PostgresHistoryRepository,
        PostgresFleetRepository,
        PostgresIdentityRepository,
        PostgresMessageRepository,
        PostgresMovementRepository,
        PostgresObservationRepository,
        PostgresOwnerManagement,
        PostgresPublicationRepository,
        PostgresRadioSetup,
        PostgresRuleRepository,
        PostgresSourceRepository,
        PostgresUpdateRepository,
        PostgresVirtualNodeRepository,
        PostgresWeatherRepository,
        PostgresWebNameRepository,
        PostgresWorkspacePageRepository,
    ),
    Account.WORKER: (Projector, CommandMaintenance, StorageMaintenance),
    Account.CONNECTORS: (
        DecodingWorker,
        DirectCollector,
        MeshCoreCollector,
        PostgresModelRequests,
        PublicationKeeper,
        PostgresIngestionRepository,
        PostgresRadioChecks,
        PostgresWeatherFeed,
        RadioCheckKeeper,
        SourceCollector,
        SourceRuntimeRepository,
        SourceSupervisor,
        VirtualNodeKeeper,
    ),
}
METHODS: dict[type, dict[str, Account]] = {
    PostgresOwnerManagement: {
        "claim": Account.CONNECTORS,
        "advance": Account.CONNECTORS,
        "finish": Account.CONNECTORS,
    },
    PostgresCommandRepository: {
        "sweep": Account.WORKER,
        "claim_next": Account.CONNECTORS,
        "settle_lost": Account.CONNECTORS,
        "end_session": Account.CONNECTORS,
        "fail_dispatch": Account.CONNECTORS,
        "add_evidence": Account.CONNECTORS,
        "ended": Account.CONNECTORS,
    },
    PostgresPublicationRepository: {
        "plan": Account.CONNECTORS,
        "report_tailnet": Account.CONNECTORS,
        "report_ports": Account.CONNECTORS,
        "sealed_access_key": Account.CONNECTORS,
        "report_access_key": Account.CONNECTORS,
        "record_key": Account.CONNECTORS,
        "record_device": Account.CONNECTORS,
        "finish": Account.CONNECTORS,
    },
    PostgresVirtualNodeRepository: {
        "plan": Account.CONNECTORS,
        "report": Account.CONNECTORS,
        "route": Account.CONNECTORS,
        "authorize_write": Account.CONNECTORS,
    },
    PostgresWebNameRepository: {
        "wanted": Account.CONNECTORS,
        "report": Account.CONNECTORS,
        "finish": Account.CONNECTORS,
    },
}
# The process beside each module runs the storage functions that the module imports. Many tests
# call such a function with a session of the owner, which would hide a missing right.
CALLERS = {
    Account.APP: (history, identities, messages, rules),
    Account.WORKER: (
        analysis_maintenance,
        maintenance,
        message_worker,
        projection,
        rule_worker,
        storage_maintenance,
    ),
}
ROLE = "process_account"


@contextmanager
def as_account(session: Session, account: Account) -> Generator[Session]:
    """Give one part of an owner's transaction only the rights of a process."""
    if session.get_bind().engine.url.username != OWNER or session.info.get(ROLE):
        yield session
        return
    # What the test itself changed belongs to the test.
    session.flush()
    session.execute(text(f"SET LOCAL ROLE {account}"))
    session.info[ROLE] = account
    try:
        yield session
        session.flush()
    finally:
        del session.info[ROLE]
        # A failed transaction ends the role by itself.
        with suppress(SQLAlchemyError):
            session.execute(text("RESET ROLE"))


def _guarded(
    original: Callable[..., Any], account: Account, position: int = 0
) -> Callable[..., Any]:
    """Run a function as its process. The argument at this position is a session, or opens one."""

    @wraps(original)
    def call(*values: Any, **named: Any) -> Any:
        given = values[position]
        if isinstance(given, Session):
            with as_account(given, account):
                return original(*values, **named)

        @contextmanager
        def transaction() -> Generator[Session]:
            with given() as session, as_account(session, account):
                yield session

        return original(*values[:position], transaction, *values[position + 1 :], **named)

    return call


def _guard_functions() -> None:
    """Replace the functions before a test module imports them."""
    guarded = {
        value: _guarded(value, account)
        # A function that the worker also calls runs as the worker.
        for account, modules in CALLERS.items()
        for module in modules
        for value in vars(module).values()
        if inspect.isfunction(value)
        and value.__module__.startswith("bunnyui.storage")
        # Migrations use this module too, as the owner. `open_days` covers it here.
        and value.__module__ != "bunnyui.storage.partition_maintenance"
        and next(iter(inspect.signature(value).parameters), "") in {"session", "transaction"}
    }
    for name, module in tuple(sys.modules.items()):
        if name.startswith("bunnyui."):
            for key, value in tuple(vars(module).items()):
                if inspect.isfunction(value) and value in guarded:
                    setattr(module, key, guarded[value])
    RuleEngine.step = _guarded(RuleEngine.step, Account.WORKER, 1)


_guard_functions()


class Accounts:
    """The connections of one test, by the owner connection that they belong to."""

    def __init__(self) -> None:
        self._known: dict[tuple[int, Account], tuple[Engine, Database]] = {}

    def database(self, owner: Engine, account: Account) -> Database:
        key = (id(owner), account)
        if key not in self._known:
            with owner.connect() as connection:
                schema = connection.execute(text("SELECT current_schema()")).scalar_one()
            url = owner.url.set(username=account.value, password=PASSWORDS[account])
            # The owner engine stays referenced, so its ID cannot name a later one.
            self._known[key] = (owner, Database(url, schema=str(schema)))
        return self._known[key][1]

    def sibling(self, database: Database, account: Account) -> Database:
        """Move from the app's connection to another account's, and leave any other one."""
        for (_, known), (owner, found) in tuple(self._known.items()):
            if found is database and known is Account.APP:
                return self.database(owner, account)
        return database

    def owner(self, database: Database) -> Database:
        """Return new owner connections to the schema of an account's connections."""
        for owner, found in self._known.values():
            if found is database:
                with owner.connect() as connection:
                    schema = connection.execute(text("SELECT current_schema()")).scalar_one()
                return Database(owner.url, schema=str(schema))
        raise LookupError("the connections belong to no account")

    def dispose(self) -> None:
        for _owner, database in self._known.values():
            database.dispose()

    def substitute(self, value: object, account: Account) -> object:
        if isinstance(value, Database) and self._owned(value.engine):
            return self.database(value.engine, account)
        if isinstance(value, Engine) and self._owned(value):
            return self.database(value, account).engine
        return value

    @staticmethod
    def _owned(engine: Engine) -> bool:
        return engine.url.username == OWNER and engine.url.password is not None


def open_days(session: Session, days: Iterable[date]) -> None:
    """Create daily partitions as the worker does, which must own what it later removes."""
    with as_account(session, Account.WORKER):
        ensure_ingestion_partitions(session, days)


def install(monkeypatch: pytest.MonkeyPatch, accounts: Accounts) -> None:
    for account, components in COMPONENTS.items():
        for component in components:
            monkeypatch.setattr(
                component, "__init__", _connected(component.__init__, account, accounts)
            )
    for component, methods in METHODS.items():
        for name, account in methods.items():
            method = _reconnected(getattr(component, name), account, accounts)
            monkeypatch.setattr(component, name, method)
    monkeypatch.setattr(Projector, "reset_epoch", _as_owner(Projector.reset_epoch, accounts))


def _connected(
    original: Callable[..., None], account: Account, accounts: Accounts
) -> Callable[..., None]:
    @wraps(original)
    def initialize(self: object, *values: Any, **named: Any) -> None:
        original(
            self,
            *(accounts.substitute(value, account) for value in values),
            **{name: accounts.substitute(value, account) for name, value in named.items()},
        )

    return initialize


def _reconnected(
    original: Callable[..., Any], account: Account, accounts: Accounts
) -> Callable[..., Any]:
    """Run one method of a repository on the connection of the process that calls it."""

    @wraps(original)
    def call(self: Any, *values: Any, **named: Any) -> Any:
        reconnected = copy(self)
        reconnected._database = accounts.sibling(self._database, account)
        return original(reconnected, *values, **named)

    return call


def _as_owner(
    original: Callable[[Projector], None], accounts: Accounts
) -> Callable[[Projector], None]:
    """Start a new epoch as the restore step does it: offline, and with the owner's account."""

    @wraps(original)
    def reset(self: Any) -> None:
        self.release()
        owner = accounts.owner(self._database)
        restore = copy(self)
        restore._database = owner
        try:
            with restore:
                original(restore)
        finally:
            owner.dispose()
        assert self.acquire()

    return reset
