"""Every name and identifier of this installation, for the search of what is about to leave."""

import re
from collections.abc import Iterator
from typing import Any

from bunnyui.domain.outbound import Aliases, AliasKind, KnownName
from bunnyui.domain.web_name import DEFAULT_LABEL
from bunnyui.storage.auth_tables import CredentialRow, OwnerRow
from bunnyui.storage.identity_tables import NodeNameRow
from bunnyui.storage.message_tables import ConversationRow
from bunnyui.storage.models import NodeProjection, SourceProjection
from bunnyui.storage.publication_tables import PublicationRow, PublicationStatusRow
from bunnyui.storage.rule_tables import RuleNotificationRow, RuleRow, RuleVersionRow
from bunnyui.storage.source_tables import (
    ChannelRow,
    NetworkRow,
    NodeIdentityRow,
    SourceConfigurationRow,
    SourceHealthRow,
)
from bunnyui.storage.virtual_node_tables import VirtualNodeRow
from bunnyui.storage.weather_tables import WeatherSiteRow
from bunnyui.storage.web_name_tables import WebNameRow, WebNameStatusRow
from sqlalchemy import select
from sqlalchemy.orm import Session

# Settings of a source that name a place, a host, an account, or a radio.
_PRIVATE_SETTINGS = (
    "hostname",
    "endpoint",
    "username",
    "expected_node_id",
    "expected_public_key",
    "mqtt_proxy_broker",
)
# The first part of every usual topic. It names no installation.
_PUBLIC_ROOT = "msh"


def read_names(session: Session) -> tuple[KnownName, ...]:
    return tuple(_names(session))


def _names(session: Session) -> Iterator[KnownName]:
    # A node keeps its alias when a source or a channel has the same name.
    for id, name in session.execute(select(NodeProjection.id, NodeProjection.name)):
        yield KnownName(name, "node", id)
        yield KnownName(id, "node", id)
    for id, name in session.execute(select(SourceProjection.id, SourceProjection.name)):
        yield KnownName(name, "source", id)
        yield KnownName(id, "source", id)
    for id, name in session.execute(select(NetworkRow.id, NetworkRow.name)):
        yield KnownName(name, "network", id)
        yield KnownName(id, "network", id)
    for id, name in session.execute(select(WeatherSiteRow.id, WeatherSiteRow.name)):
        yield KnownName(name, "site", id)
        yield KnownName(id, "site", id)
    for id, settings in session.execute(
        select(SourceConfigurationRow.id, SourceConfigurationRow.settings)
    ):
        yield from _settings(id, settings)
    # A present name of anything wins over what a node was called before.
    yield from _node_names(session)
    for statement in (
        select(ChannelRow.name),
        select(ConversationRow.channel),
        select(VirtualNodeRow.name),
        select(PublicationRow.label),
        select(OwnerRow.username),
        select(CredentialRow.name),
        select(RuleRow.draft["name"].astext),
        select(RuleVersionRow.definition["name"].astext).distinct(),
        select(RuleNotificationRow.rule_name).distinct(),
        select(RuleNotificationRow.source_name).distinct(),
    ):
        yield from (KnownName(str(name)) for name in session.scalars(statement) if name)
    for health in session.scalars(select(SourceHealthRow.payload)):
        channels: dict[str, Any] = health.get("radio_channel_names") or {}
        yield from (KnownName(str(name)) for name in channels.values() if name)
    for status in session.scalars(select(PublicationStatusRow.tailnet)):
        if status and status.get("full_name"):
            yield KnownName(str(status["full_name"]))
    yield from _web_name(session)


def _web_name(session: Session) -> Iterator[KnownName]:
    """The label of most installations is the name of this program, which hides nothing."""
    report = WebNameStatusRow.report
    query = select(
        WebNameRow.label, report["full_name"].astext, report["account"].astext
    ).outerjoin(WebNameStatusRow)
    for label, full_name, account in session.execute(query):
        if label != DEFAULT_LABEL:
            yield KnownName(label)
        for name in full_name, account:
            if name:
                yield KnownName(name)


def _node_names(session: Session) -> Iterator[KnownName]:
    """Yield the reported names of each node, the latest first, and every form of its ID."""
    shortened: set[str] = set()
    for id, name, short in session.execute(
        select(NodeNameRow.node_id, NodeNameRow.name, NodeNameRow.short).order_by(
            NodeNameRow.seen_at.desc(), NodeNameRow.node_id, NodeNameRow.name
        )
    ):
        if short:
            shortened.add(id)
        yield KnownName(name, "node", id)
    for id, number, key in session.execute(
        select(NodeIdentityRow.id, NodeIdentityRow.native_id, NodeIdentityRow.native_key)
    ):
        if number is not None:
            native = f"!{number:08x}"
            yield KnownName(native, "node", id)
            yield KnownName(native[1:], "node", id)
            # A small number in a question is a count or an hour, not the ID of a node.
            if number > 9999:
                yield KnownName(str(number), "node", id)
            # A radio without a chosen name shows the end of its ID. Such an end can also be a
            # year or a word, so with another short name only an unmistakable one counts.
            end = native[-4:]
            if id not in shortened or not (end.isdigit() or end.isalpha()):
                yield KnownName(end, "node", id)
        if key is not None:
            yield KnownName(key, "node", id)
    for id, name in session.execute(
        select(RuleNotificationRow.node_id, RuleNotificationRow.node_name)
        .where(RuleNotificationRow.node_id.is_not(None), RuleNotificationRow.node_name.is_not(None))
        .distinct()
    ):
        yield KnownName(str(name), "node", str(id))


def _settings(id: str, settings: dict[str, Any]) -> Iterator[KnownName]:
    if name := settings.get("name"):
        yield KnownName(str(name), "source", id)
    for field in _PRIVATE_SETTINGS:
        if value := settings.get(field):
            yield KnownName(str(value))
            # A person names a host without its port.
            host, colon, port = str(value).rpartition(":")
            if colon and port.isdigit():
                yield KnownName(host.strip("[]"))
    for topic in settings.get("topics") or ():
        yield KnownName(str(topic))
        # The part that the owner chose ends at a wildcard, or at the version of the protocol.
        for root in re.split(r"/?[+#]", str(topic), maxsplit=1)[0], str(topic).split("/2/")[0]:
            if root and root != _PUBLIC_ROOT:
                yield KnownName(root)


def read_labels(session: Session, aliases: Aliases) -> dict[tuple[AliasKind, str], str]:
    found: dict[tuple[AliasKind, str], str] = {}
    tables: tuple[tuple[AliasKind, Any], ...] = (
        ("node", NodeProjection),
        ("source", SourceProjection),
        ("network", NetworkRow),
        ("site", WeatherSiteRow),
    )
    for kind, table in tables:
        ids = [id for known, id in aliases.given if known == kind]
        rows = session.execute(select(table.id, table.name).where(table.id.in_(ids)))
        found.update({(kind, str(id)): str(name) for id, name in rows})
    return found
