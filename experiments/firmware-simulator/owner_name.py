"""Check the production name exchange with one disposable meshtasticd on loopback."""

import secrets

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.local_owner import LocalOwnerExchange
from local_link import LocalLink


def run() -> None:
    with LocalLink() as link:
        secret = secrets.token_bytes(32)

        def read() -> ExchangeResult:
            return link.exchange(
                LocalOwnerExchange(
                    link.node, "read", revision_key=secret, local_public_key=link.public_key
                )
            )

        def change(snapshot: ExchangeResult, name: object) -> ExchangeResult:
            return link.exchange(
                LocalOwnerExchange(
                    link.node,
                    "rename",
                    revision_key=secret,
                    local_public_key=link.public_key,
                    expected_revision=snapshot.revision,
                    long_name=str(name),
                )
            )

        original = read()
        assert original.state == "read" and original.value
        if original.code == "owner_name_read_only":
            blocked = change(original, "Fictional Meadow")
            assert blocked.state == "rejected" and blocked.code == original.code
            link.accept_owner()
        baseline = read()
        assert (
            baseline.state == "read" and baseline.code is None and baseline.value == original.value
        )
        edited = change(baseline, "Fictional Meadow")
        assert edited.state == "verified" and edited.value == "Fictional Meadow", edited.state
        restored = change(edited, original.value)
        assert restored.state == "verified" and restored.revision == baseline.revision
    print("Verified the simulated radio rename and restored its complete baseline owner record.")


if __name__ == "__main__":
    run()
