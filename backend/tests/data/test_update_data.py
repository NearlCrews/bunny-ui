"""The comparison of two installations must see a loss, and must not invent one."""

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from deploy import fixture, update_data

NAMES = "\n".join(("a,Fictional boat", "b,Fictional house")) + "\n"
STATUS = "a,waits\n"


def taken(directory: Path, **changed: str) -> Path:
    """Write what `take` writes, for four small tables."""
    directory.mkdir()
    tables = {"web_name": NAMES, "web_name_status": STATUS, "message_text": "", "message_input": ""}
    summary: dict[str, Any] = {}
    for name, data in (tables | changed).items():
        (directory / f"{name}.csv").write_text(data)
        summary[name] = {
            "rows": data.count("\n"),
            "sha256": hashlib.sha256(data.encode()).hexdigest(),
            "columns": ["id", "body"],
            "key": ["id"],
        }
    (directory / "summary.json").write_text(json.dumps(summary))
    (directory / "form.sql").write_text("")
    (directory / "secrets.txt").write_text("")
    return directory


def compare(before: Path, after: Path, like: str) -> None:
    rules, form = update_data.MODES[like]
    update_data.compare(before, after, rules, form=form, restored=like == "restored")


def test_a_restore_may_only_lose_what_a_backup_leaves_out(tmp_path: Path) -> None:
    before = taken(tmp_path / "before")
    no_status = taken(tmp_path / "no-status", web_name_status="")
    compare(before, no_status, "restored")
    with pytest.raises(update_data.Failure):
        compare(before, no_status, "stopped")
    fewer_names = taken(tmp_path / "fewer-names", web_name="a,Fictional boat\n")
    with pytest.raises(update_data.Failure):
        compare(before, fewer_names, "restored")
    # A new table of this kind needs its rule too.
    assert set(fixture.TRANSIENT_TABLES) <= update_data.RESTORED.keys()


@pytest.mark.parametrize("like", update_data.MODES)
def test_a_lost_message_is_found_in_every_comparison(tmp_path: Path, like: str) -> None:
    before = taken(tmp_path / "before", message_text="a,Fictional text\n")
    compare(before, taken(tmp_path / "same", message_text="a,Fictional text\n"), like)
    with pytest.raises(update_data.Failure):
        compare(before, taken(tmp_path / "lost"), like)


class Receiver:
    """Stands in for an installation that writes down some of the packets."""

    def __init__(self, dropped: int) -> None:
        self.dropped = dropped
        self.receipts = 7

    def docker(self, *_arguments: str) -> bytes:
        return b""

    def container(self, service: str) -> str:
        return service

    def note(self) -> dict[str, str]:
        return {"source": "fictional"}

    def records(self, *, action: str, count: int = 0, **_request: Any) -> dict[str, int]:
        if action == "admit":
            self.receipts += count - self.dropped
        return {"receipts": self.receipts}


def test_every_packet_must_be_received() -> None:
    update_data.receive(Receiver(0), 5)  # type: ignore[arg-type]
    with pytest.raises(update_data.Failure, match="4 of 5"):
        update_data.receive(Receiver(1), 5)  # type: ignore[arg-type]
