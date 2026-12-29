# Virtual nodes design reference

Status: accepted M5a interface under owned synthetic verification. The captures come from the compiled fixture on December 25, 2026. All names, nodes, and addresses are fictional.

| Capture | Shows |
| --- | --- |
| [Connected](connected-1440.png) | The addresses for apps, the radio, the connected apps, and the refused requests. |
| [Paused](paused-1440.png) | The notice that nothing can be sent, because transmissions are paused. |
| [Radio away](radio-lost-320.png) | The same section at 320 pixels while the radio is not connected. |
| [Turn on](turn-on-1440.png) | The review that names each network says that no password protects the port, and says that apps receive the channel keys. |
| [Settings changes](allow-1440.png) | The review before apps can change the radio's settings for 1 hour. |
| [Remote node](remote-node-1440.png) | The gateway and the remote node as separate facts, without settings changes. |
| [200% zoom](zoom-200.png) | The section after a person turned it on and renamed it with the keyboard alone. |
| [Editor](editor-1440.png) and [compact editor](editor-320.png) | The radio, the port, the networks, and the optional remote node. |

`tests/foundation/virtual-nodes.spec.ts` creates these captures again in the ignored review cache, and checks each state for accessibility problems and sideways scrolling. The captures do not show that a real app or radio was connected.

See the [feature reference](../features/virtual-nodes.md) for behavior, and the [service guide](../../../backend/VIRTUAL_NODES.md) for limits.
