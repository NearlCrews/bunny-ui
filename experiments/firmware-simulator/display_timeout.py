"""Check the production display timeout exchange, with the restart that each change causes."""

import secrets
import time

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.local_display import LocalDisplayExchange
from local_link import LocalLink

SECRET = secrets.token_bytes(32)


def read(link: LocalLink) -> ExchangeResult:
    result = link.exchange(LocalDisplayExchange(link.node, revision_key=SECRET))
    assert result.state == "read", result
    return result


def change(seconds: int) -> ExchangeResult:
    """Send one change, wait for the restart, and check the saved section on a new connection."""
    with LocalLink() as link:
        node = link.node
        op = LocalDisplayExchange(
            node, revision_key=SECRET, expected_revision=read(link).revision, seconds=seconds
        )
        started = time.monotonic()
        sent = link.exchange(op)
        assert sent.state == "restarting"
        link.restarts()
        print(f"The firmware restarted {time.monotonic() - started:.1f} s after the change.")
    # The listener of the ending process can still accept a connection for a moment.
    time.sleep(3)
    with LocalLink() as link:
        assert link.node == node
        result = link.exchange(
            LocalDisplayExchange(
                node, revision_key=SECRET, seconds=seconds, expected_section=sent.section
            )
        )
        assert result.state == "verified" and result.value == seconds, result
        return result


def run() -> None:
    with LocalLink() as link:
        baseline = read(link)
        assert isinstance(baseline.value, int)
        stale = link.exchange(
            LocalDisplayExchange(
                link.node, revision_key=SECRET, expected_revision="0" * 64, seconds=45
            )
        )
        assert stale.state == "rejected" and stale.code == "owner_changed"
    # Zero is stored as it is. The firmware replaces it with its default when it uses the value.
    for seconds in (45, 0):
        change(seconds)
    restored = change(baseline.value)
    assert restored.revision == baseline.revision
    print("Verified the simulated display timeout and restored its complete display section.")


if __name__ == "__main__":
    run()
