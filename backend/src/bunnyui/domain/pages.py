"""Bounded keyset pages tied to a query, a time range, and a restore epoch."""

import base64
import binascii
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from typing import Literal, cast

from bunnyui.domain.identity_views import LinkedIdentityScope
from bunnyui.domain.observations import Cursor, InvalidCursor, require_utc
from bunnyui.domain.workspace import TimeRange, WorkspaceFilters, WorkspaceQuery

PageKind = Literal[
    "nodes", "links", "traffic", "receptions", "sources", "networks", "rollups", "fleet"
]
MAX_PAGE_SIZE = 500
MAX_PAGE_TOKEN = 4096
_KINDS = frozenset(
    {"nodes", "links", "traffic", "receptions", "sources", "networks", "rollups", "fleet"}
)
_KEY_LENGTHS = {
    "nodes": 1,
    "links": 5,
    "traffic": 2,
    "receptions": 3,
    "sources": 1,
    "networks": 1,
    "fleet": 1,
}


class InvalidPageToken(ValueError):
    """The page token does not describe this supported query."""


class PageEpochChanged(ValueError):
    """A restore invalidated a multi-request traversal; start again."""


@dataclass(frozen=True)
class PageRequest:
    limit: int = 100
    cursor: str | None = None

    def __post_init__(self) -> None:
        if type(self.limit) is not int or not 1 <= self.limit <= MAX_PAGE_SIZE:
            raise ValueError("page limit must be between 1 and 500")
        if self.cursor is not None and not 1 <= len(self.cursor) <= MAX_PAGE_TOKEN:
            raise InvalidPageToken("invalid page cursor")


@dataclass(frozen=True)
class Page[Row]:
    cursor: str
    items: tuple[Row, ...]
    total: int
    next_cursor: str | None
    changed_since_start: bool
    range: TimeRange | None = None
    linked_identity: LinkedIdentityScope | None = None


def query_fingerprint(filters: WorkspaceFilters, *, subject: str | None = None) -> str:
    """Bind a traversal to non-secret selectors, including a reception's parent."""
    return selection_fingerprint([asdict(filters), subject])


def selection_fingerprint(value: object) -> str:
    """Describe non-secret query context; this is not an authorization token."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


@dataclass(frozen=True)
class PageToken:
    kind: PageKind
    started_at: Cursor
    filter_digest: str
    range: TimeRange | None
    last_key: tuple[str, ...]
    data_marker: str | None = None

    def __post_init__(self) -> None:
        if self.data_marker is not None and (
            len(self.data_marker) != 64
            or any(value not in "0123456789abcdef" for value in self.data_marker)
        ):
            raise InvalidPageToken("invalid data marker")
        if self.kind not in _KINDS:
            raise InvalidPageToken("unsupported page kind")
        if (
            len(self.filter_digest) != 64
            or any(value not in "0123456789abcdef" for value in self.filter_digest)
            or not self.last_key
            or len(self.last_key) > 8
            or any(len(value) > 2048 for value in self.last_key)
        ):
            raise InvalidPageToken("invalid page context")
        if self.kind in _KEY_LENGTHS and len(self.last_key) != _KEY_LENGTHS[self.kind]:
            raise InvalidPageToken("invalid page key")
        try:
            keys = list(self.last_key)
            for value in keys:
                if "\x00" in value:
                    raise ValueError("invalid key text")
                value.encode("utf-8")
            if self.kind in {"traffic", "rollups", "receptions"}:
                at = datetime.fromisoformat(keys[1 if self.kind == "receptions" else 0])
                require_utc(at)
            if self.kind == "receptions" and keys[0] not in {"0", "1"}:
                raise ValueError("invalid reception ordering")
        except (ValueError, UnicodeError) as error:
            raise InvalidPageToken("invalid page key") from error
        if self.range is not None:
            try:
                if self.kind == "rollups":
                    require_utc(self.range.since)
                    require_utc(self.range.until)
                    if (
                        not timedelta(0)
                        < self.range.until - self.range.since
                        <= timedelta(days=2400)
                    ):
                        raise ValueError("summary range exceeds its bucket limit")
                else:
                    WorkspaceQuery(range=self.range)
            except ValueError as exc:
                raise InvalidPageToken("invalid page interval") from exc

    def encode(self) -> str:
        value = [
            2 if self.data_marker is not None else 1,
            self.kind,
            str(self.started_at),
            self.filter_digest,
            [self.range.since.isoformat(), self.range.until.isoformat()]
            if self.range is not None
            else None,
            self.last_key,
        ]
        if self.data_marker is not None:
            value.append(self.data_marker)
        token = (
            base64.urlsafe_b64encode(
                json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()
            )
            .decode()
            .rstrip("=")
        )
        if len(token) > MAX_PAGE_TOKEN:
            raise InvalidPageToken("page context exceeds its size limit")
        return token

    @classmethod
    def decode(cls, value: object) -> PageToken:
        try:
            if not isinstance(value, str) or not 1 <= len(value) <= MAX_PAGE_TOKEN:
                raise ValueError
            data: object = json.loads(
                base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
            )
            if not isinstance(data, list):
                raise ValueError
            fields = cast(list[object], data)
            if len(fields) not in {6, 7}:
                raise ValueError
            version, kind, started, digest, interval, key = fields[:6]
            if type(version) is not int or (version, len(fields)) not in {(1, 6), (2, 7)}:
                raise ValueError
            marker = fields[6] if version == 2 else None
            if version == 2 and not isinstance(marker, str):
                raise ValueError
            if not all(isinstance(item, str) for item in (kind, started, digest)):
                raise ValueError
            if not isinstance(key, list) or any(
                not isinstance(item, str) for item in cast(list[object], key)
            ):
                raise ValueError
            period = None
            if interval is not None:
                if (
                    not isinstance(interval, list)
                    or len(cast(list[object], interval)) != 2
                    or any(not isinstance(item, str) for item in cast(list[object], interval))
                ):
                    raise ValueError
                since, until = cast(list[str], interval)
                period = TimeRange(datetime.fromisoformat(since), datetime.fromisoformat(until))
            return cls(
                cast(PageKind, kind),
                Cursor.parse(cast(str, started)),
                cast(str, digest),
                period,
                tuple(cast(list[str], key)),
                cast(str | None, marker),
            )
        except (ValueError, TypeError, UnicodeError, binascii.Error, InvalidCursor) as exc:
            raise InvalidPageToken("invalid page cursor") from exc

    def validate(
        self, *, kind: PageKind, current: Cursor, filter_digest: str, period: TimeRange | None
    ) -> bool:
        """Return whether data changed; a page is not a cross-request snapshot."""
        if self.kind != kind or self.filter_digest != filter_digest or self.range != period:
            raise InvalidPageToken("page cursor belongs to another query")
        if self.started_at.epoch != current.epoch:
            raise PageEpochChanged("the restored database requires a new traversal")
        if self.started_at.sequence > current.sequence:
            raise InvalidPageToken("page cursor is ahead of this database")
        return self.started_at.sequence != current.sequence
