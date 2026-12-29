"""Run only in this isolated SDK environment against a fixture loopback server."""

from __future__ import annotations

import argparse
import json
import time

from meshtastic.protobuf import mesh_pb2
from meshtastic.tcp_interface import TCPInterface


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be in 1..65535")
    interface = TCPInterface(hostname="127.0.0.1", portNumber=args.port)
    try:
        deadline = time.monotonic() + 3
        while interface.queueStatus is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert interface.queueStatus is not None, "initial heartbeat did not complete"
        assert not interface.localNode.localConfig.security.private_key
        assert interface.myInfo is not None
        assert interface.nodesByNum
        print(
            json.dumps(
                {
                    "client": "meshtastic-python2.7.11",
                    "connected": interface.isConnected.is_set(),
                    "own_node": interface.myInfo.my_node_num,
                    "nodes": len(interface.nodesByNum),
                    "channels": len(interface.localNode.channels),
                    "security_private_key_empty": not bool(
                        interface.localNode.localConfig.security.private_key
                    ),
                    "rssi_has_presence": mesh_pb2.MeshPacket.DESCRIPTOR.fields_by_name[
                        "rx_rssi"
                    ].has_presence,
                }
            )
        )
    finally:
        interface.close()


if __name__ == "__main__":
    main()
