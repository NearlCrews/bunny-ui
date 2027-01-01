"""Alembic receives a connection from the locked migration composition."""

from importlib import import_module
from importlib.util import find_spec

from alembic import context
from bunnyui.storage.models import Base
from sqlalchemy.engine import Connection

import_module("bunnyui.storage.replay")
import_module("bunnyui.storage.source_tables")
import_module("bunnyui.storage.ingest_tables")
import_module("bunnyui.storage.evidence_tables")
import_module("bunnyui.storage.rollup_tables")
import_module("bunnyui.storage.retention_tables")
import_module("bunnyui.storage.identity_tables")
import_module("bunnyui.storage.command_tables")
import_module("bunnyui.storage.virtual_node_tables")
import_module("bunnyui.storage.publication_tables")
import_module("bunnyui.storage.message_tables")
import_module("bunnyui.storage.analysis_tables")
import_module("bunnyui.storage.summary_tables")
import_module("bunnyui.storage.weather_tables")
import_module("bunnyui.storage.update_tables")
import_module("bunnyui.storage.web_name_tables")
import_module("bunnyui.storage.radio_setup_tables")

if find_spec("bunnyui.storage.auth_tables") is not None:
    import_module("bunnyui.storage.auth_tables")

connection = context.config.attributes.get("connection")
if not isinstance(connection, Connection):
    raise RuntimeError("migrations require the application-provided locked connection")
context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
with context.begin_transaction():
    context.run_migrations()
