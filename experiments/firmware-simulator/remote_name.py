"""Check the production remote name exchange with two disposable radios that hear each other."""

import secrets
import time

from bunnyui.domain.owner_management import OwnerQualification
from bunnyui.domain.setting_exchange import ExchangeResult
from bunnyui_meshtastic.generated.meshtastic import (
    admin_pb2,
    config_pb2,
    mesh_pb2,
    portnums_pb2,
)
from bunnyui_meshtastic.remote_owner import RemoteOwnerExchange
from local_link import LocalLink

SECRET = secrets.token_bytes(32)
TESTED = {
    OwnerQualification(
        "mesh", mesh_pb2.PORTDUINO, "2.8.3.65961e2", config_pb2.Config.DeviceConfig.CLIENT
    )
}


def set_region(port: int) -> None:
    """A new radio has no region, so it neither sends nor encrypts for another radio."""
    lora = config_pb2.Config.LoRaConfig(
        use_preset=True, region=config_pb2.Config.LoRaConfig.US, hop_limit=3, tx_enabled=True
    )
    with LocalLink(port) as link:
        link.tell(admin_pb2.AdminMessage(set_config=config_pb2.Config(lora=lora)))
        time.sleep(2)


def introduce(link: LocalLink, other: LocalLink) -> None:
    contact = admin_pb2.SharedContact(node_num=other.node)
    contact.user.long_name, contact.user.short_name = "Fictional radio", "FR"
    contact.user.public_key = other.public_key
    link.tell(admin_pb2.AdminMessage(add_contact=contact))


def exchange(local: LocalLink, remote: LocalLink, op: RemoteOwnerExchange) -> ExchangeResult:
    """Carry each simulated transmission to the other radio until the exchange ends."""
    local.send(op.start())
    deadline = time.monotonic() + 45
    while time.monotonic() < deadline:
        for link, other in ((local, remote), (remote, local)):
            for message in link.waiting(0.05):
                if message.packet.decoded.portnum == portnums_pb2.SIMULATOR_APP:
                    other.send(mesh_pb2.ToRadio(packet=message.packet).SerializeToString())
                elif link is local:
                    for body in op.receive(message):
                        link.send(body)
                    if op.result is not None:
                        return op.result
    raise AssertionError("Missing result")


def ask(
    local: LocalLink, remote: LocalLink, snapshot: ExchangeResult | None = None, name: object = None
) -> ExchangeResult:
    op = RemoteOwnerExchange(
        local.node,
        remote.node,
        remote.public_key,
        TESTED,
        revision_key=SECRET,
        expected_revision=snapshot.revision if snapshot else None,
        long_name=str(name) if snapshot else None,
    )
    return exchange(local, remote, op)


def settle(link: LocalLink) -> None:
    link.restarts()
    # The listener of the ending process can still accept a connection for a moment.
    time.sleep(3)


def allow(remote: LocalLink, administrator: bytes) -> None:
    """List the administrator's key on the second radio, over that radio's own connection."""
    wanted = admin_pb2.AdminMessage(get_config_request=admin_pb2.AdminMessage.SECURITY_CONFIG)
    section = remote.ask(wanted).get_config_response
    section.security.admin_key.append(administrator)
    remote.accept_owner()
    remote.tell(admin_pb2.AdminMessage(set_config=section))
    settle(remote)


def change(local: LocalLink, snapshot: ExchangeResult, name: object) -> ExchangeResult:
    """Change the second radio's name, and wait for the restart that follows."""
    with LocalLink(4404) as remote:
        result = ask(local, remote, snapshot, name)
        assert result.state == "verified" and result.value == name, result
        settle(remote)
        return result


def run() -> None:
    set_region(4403)
    set_region(4404)
    with LocalLink() as local:
        with LocalLink(4404) as remote:
            assert local.node != remote.node and local.public_key != remote.public_key
            introduce(local, remote)
            introduce(remote, local)
            refused = ask(local, remote)
            assert refused.code == "owner_remote_unauthorized", refused
            allow(remote, local.public_key)
        with LocalLink(4404) as remote:
            original = ask(local, remote)
            assert original.state == "read" and original.value and original.code is None, original
        edited = change(local, original, "Fictional Ridge")
        with LocalLink(4404) as remote:
            stale = ask(local, remote, original, "Fictional Valley")
            assert stale.state == "rejected" and stale.code == "owner_changed", stale
        restored = change(local, edited, original.value)
        assert restored.revision == original.revision
    print("Refused without the administrator key, then changed and restored a remote name.")


if __name__ == "__main__":
    run()
