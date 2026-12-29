"""Real process fencing for one fictional radio endpoint across protocols and identities."""

import multiprocessing
import os
import signal
from multiprocessing.connection import Connection
from pathlib import Path

import pytest
from bunnyui.domain.direct_sources import DirectSettings
from bunnyui.domain.meshcore_sources import MeshCoreSettings
from bunnyui.domain.radio_settings import RadioTransport
from bunnyui.domain.runtime_sources import RuntimeSource
from bunnyui.domain.sources import SourceError
from bunnyui.runtime.source_supervisor import radio_lock_keys, source_process_lock

ADDRESS, OTHER_ADDRESS = "AA:BB:CC:DD:EE:01", "AA:BB:CC:DD:EE:02"
HOST = "Gateway.invalid"
KEYS = {"meshcore": "a1" * 32, "meshcore-other": "b2" * 32}


def source(
    radio: str, endpoint: str, transport: RadioTransport = "ble", port: int = 4403
) -> RuntimeSource:
    settings = (
        DirectSettings("Fictional direct", "fictional", transport, endpoint, "!11223344", port)
        if radio == "meshtastic"
        else MeshCoreSettings(
            "Fictional companion",
            "fictional",
            "companion",
            transport,
            endpoint,
            KEYS[radio],
            port,
        )
    )
    return RuntimeSource("fictional-" + radio, 1, 1, "fictional", settings, None, ())


def hold_endpoint(directory: Path, configured: RuntimeSource, ready: Connection) -> None:
    """Only private lock files are opened; no Bluetooth, network, or radio access occurs."""
    descriptors: list[int] = []
    try:
        for key in radio_lock_keys(configured):
            descriptors.append(source_process_lock(directory, key))
        ready.send("locked")
        while True:
            signal.pause()
    finally:
        ready.close()
        for descriptor in descriptors:
            os.close(descriptor)


def check_handoff(
    directory: Path, running: RuntimeSource, replacement: RuntimeSource, unrelated: RuntimeSource
) -> None:
    """Fence a replacement until SIGKILL ends the owner, but never an unrelated endpoint."""
    context = multiprocessing.get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    child = context.Process(target=hold_endpoint, args=(directory, running, sender))
    child.start()
    sender.close()
    try:
        assert receiver.poll(5), "The fictional owner did not acquire its private locks"
        assert receiver.recv() == "locked"
        # Distinct radio identities still share the case-normalized endpoint lock.
        identity, shared = radio_lock_keys(replacement)
        assert identity != radio_lock_keys(running)[0]
        os.close(source_process_lock(directory, identity))
        with pytest.raises(SourceError, match="source_lock_unavailable"):
            source_process_lock(directory, shared)
        os.close(source_process_lock(directory, radio_lock_keys(unrelated)[1]))
        child.kill()
        child.join(timeout=5)
        assert not child.is_alive() and child.exitcode == -signal.SIGKILL
        descriptors: list[int] = []
        try:
            for key in radio_lock_keys(replacement):
                descriptors.append(source_process_lock(directory, key))
        finally:
            for descriptor in descriptors:
                os.close(descriptor)
    finally:
        if child.is_alive():
            child.kill()
            child.join(timeout=5)
        child.close()
        receiver.close()


HANDOFFS = pytest.mark.parametrize(
    ("owner", "successor"),
    [("meshtastic", "meshcore"), ("meshcore", "meshtastic"), ("meshcore", "meshcore-other")],
)


@HANDOFFS
def test_bluetooth_successor_waits_for_endpoint_owner_exit_then_acquires_after_sigkill(
    tmp_path: Path, owner: str, successor: str
) -> None:
    check_handoff(
        tmp_path,
        source(owner, ADDRESS.lower()),
        source(successor, ADDRESS),
        source(successor, OTHER_ADDRESS),
    )


@HANDOFFS
def test_tcp_successor_waits_for_endpoint_owner_exit_then_acquires_after_sigkill(
    tmp_path: Path, owner: str, successor: str
) -> None:
    check_handoff(
        tmp_path,
        source(owner, HOST.lower(), "tcp", 5000),
        source(successor, HOST.upper(), "tcp", 5000),
        source(successor, HOST, "tcp", 5001),
    )
