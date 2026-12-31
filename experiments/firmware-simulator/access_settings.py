"""Check the settings that can cut off access: the modem preset, and a restart."""

import secrets
import time
from typing import cast

from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.generated.meshtastic import admin_pb2, config_pb2
from bunnyui_meshtastic.local_preset import LocalPresetExchange
from bunnyui_meshtastic.local_restart import LocalRestartExchange
from local_link import LocalLink

SECRET = secrets.token_bytes(32)
LoRa = config_pb2.Config.LoRaConfig


def section(link: LocalLink) -> LoRa:
    wanted = admin_pb2.AdminMessage(get_config_request=admin_pb2.AdminMessage.LORA_CONFIG)
    return link.ask(wanted).get_config_response.lora


def change_preset(link: LocalLink, seen: ExchangeResult, value: int) -> ExchangeResult:
    before = section(link)
    result = link.exchange(
        LocalPresetExchange(
            link.node, revision_key=SECRET, expected_revision=seen.revision, value=value
        )
    )
    assert result.state == "verified" and result.value == value, (result, section(link))
    before.modem_preset = cast(LoRa.ModemPreset, value)
    assert section(link) == before
    return result


def run() -> None:
    with LocalLink() as link:
        node = link.node
        lora = LoRa(use_preset=True, region=LoRa.US, hop_limit=3, tx_enabled=True)
        link.tell(admin_pb2.AdminMessage(set_config=config_pb2.Config(lora=lora)))
        time.sleep(1)
    with LocalLink() as link:
        # A first region gives the radio its key, and its node number follows the key.
        node = link.node
        started = time.monotonic()
        original = link.exchange(LocalPresetExchange(node, revision_key=SECRET))
        assert original.state == "read" and original.value == LoRa.LONG_FAST, original
        baseline = section(link)
        medium = change_preset(link, original, LoRa.MEDIUM_FAST)
        stale = link.exchange(
            LocalPresetExchange(
                node, revision_key=SECRET, expected_revision=original.revision, value=6
            )
        )
        assert stale.state == "rejected" and stale.code == "owner_changed", stale
        restored = change_preset(link, medium, LoRa.LONG_FAST)
        assert restored.revision == original.revision and section(link) == baseline
        # The firmware's restart after a saved change would come within this time.
        time.sleep(max(0, 10 - (time.monotonic() - started)))
        counted = link.exchange(LocalRestartExchange(node, link.starts, revision_key=SECRET))
        # This build has no counter, so BunnyUI offers no restart for it.
        assert link.starts == 0 and counted.code == "owner_restart_uncounted", counted
        # The request itself still works. Pretend that the radio had counted one start.
        seen = link.exchange(LocalRestartExchange(node, 1, revision_key=SECRET))
        sent = link.exchange(
            LocalRestartExchange(
                node, 1, revision_key=SECRET, expected_revision=seen.revision, value=2
            )
        )
        assert sent.state == "restarting", sent
        link.restarts()
    # The listener of the ending process can still accept a connection for a moment.
    time.sleep(3)
    with LocalLink() as link:
        assert link.node == node and section(link) == baseline
        check = link.exchange(
            LocalRestartExchange(
                node, link.starts, revision_key=SECRET, value=2, expected_section=sent.section
            )
        )
        # Without a counter, a new connection proves no restart.
        assert check.state == "mismatch", check
    print("Changed and restored the preset without a restart, then restarted the radio once.")


if __name__ == "__main__":
    run()
