"""Keep the names that each node reported, so that none of them can leave with a question.

A node has one present name, and people remember its earlier ones and its short name. Every
report counts here, also a cached or repeated one, because it can be the only one that has
a name.
"""

from datetime import datetime

from bunnyui.storage.identity_tables import NodeNameRow
from sqlalchemy import select
from sqlalchemy.orm import Session

# Names are not authenticated, so a sender must not be able to fill the table.
MAX_NAMES = 20


def remember_names(
    session: Session, node_id: str, at: datetime, name: str | None, short_name: str | None = None
) -> None:
    """Store what a node called itself. The names that were not seen for longest go first."""
    reported = {text: text == short_name for text in (name, short_name) if text}
    if not reported:
        return
    rows = {
        row.name: row
        for row in session.scalars(select(NodeNameRow).where(NodeNameRow.node_id == node_id))
    }
    for text, short in reported.items():
        row = rows.get(text)
        if row is None:
            rows[text] = row = NodeNameRow(node_id=node_id, name=text, short=short, seen_at=at)
            session.add(row)
        else:
            row.short = row.short or short
            row.seen_at = max(row.seen_at, at)
    oldest_last = sorted(rows.values(), key=lambda row: (row.seen_at, row.name), reverse=True)
    for row in oldest_last[MAX_NAMES:]:
        if row in session.new:
            session.expunge(row)
        else:
            session.delete(row)
