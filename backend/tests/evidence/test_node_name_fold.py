"""The searchable form of a node name is exactly Python's case folding of it."""

import sys
from dataclasses import replace
from datetime import timedelta

import pytest
from bunnyui.domain.ingestion import NodeClaim
from bunnyui.domain.sources import mesh_node_id
from bunnyui.storage.database import Database
from bunnyui.storage.models import NODE_NAME_FOLD_LIMIT, NODE_NAME_LIMIT, NodeProjection
from sqlalchemy import select

from backend.tests.mqtt.test_ingestion import NOW, apply, delivery, observation, seed

SENDER = 0x12345678
SHARP = "Stra\N{LATIN SMALL LETTER SHARP S}e"


@pytest.mark.parametrize(
    ("name", "folded"),
    [
        ("Hilltop", "hilltop"),
        # Lowercasing alone leaves most of these names in another form.
        (SHARP, "strasse"),
        ("\N{GREEK SMALL LETTER FINAL SIGMA}", "\N{GREEK SMALL LETTER SIGMA}"),
        ("\N{LATIN CAPITAL LETTER I WITH DOT ABOVE}zmir", "i\N{COMBINING DOT ABOVE}zmir"),
        ("\N{LATIN SMALL LIGATURE FI}eld", "field"),
        ("", ""),
    ],
)
def test_assignment_folds_the_name(name: str, folded: str) -> None:
    node = NodeProjection(name=name)
    assert (node.name, node.name_fold) == (name, folded)
    node.name = "Renamed"
    assert node.name_fold == "renamed"


@pytest.mark.parametrize("value", [None, 7, b"name"])
def test_name_must_be_text(value: object) -> None:
    node = NodeProjection(name="Kept")
    with pytest.raises(TypeError, match="must be text"):
        setattr(node, "name", value)  # noqa: B010 - The type checker rejects the assignment.
    assert (node.name, node.name_fold) == ("Kept", "kept")


def test_longest_name_always_fits_after_folding() -> None:
    longest = max(len(chr(code).casefold()) for code in range(sys.maxunicode + 1))
    assert NODE_NAME_LIMIT * longest <= NODE_NAME_FOLD_LIMIT


@pytest.mark.integration
def test_projected_name_and_its_folded_form_change_together(database: Database) -> None:
    repository = seed(database)
    query = select(NodeProjection.name, NodeProjection.name_fold).where(
        NodeProjection.id == mesh_node_id("fictional-network", SENDER)
    )
    for index, (name, folded) in enumerate(((SHARP, "strasse"), ("HILLTOP", "hilltop"))):
        data = replace(
            observation(NOW + timedelta(hours=index)),
            packet_id=50 + index,
            packet_type="nodeinfo",
            port=4,
            node_claim=NodeClaim(SENDER, name),
        )
        apply(database, repository, delivery(f"name-{index}", data))
        with database.session() as session:
            assert session.execute(query).one() == (name, folded)
