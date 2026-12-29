# Messages design reference

Status: accepted M5b interface under owned synthetic verification. The captures come from the compiled fixture on December 25, 2026. All names, nodes, and messages are fictional.

| Capture | Shows |
| --- | --- |
| [Channel](channel-1440.png) | The list beside a channel, which opened at its newest message, with the mark for new messages. |
| [States](states-1440.png) | Every delivery state of a direct message, an expired text, and a conflicting copy. The window is taller than usual, so that all of them fit. |
| [Decoded message](decoded-1440.png) | A channel message that a job decoded later, with its details open. |
| [Storage review](store-1440.png) | The review before a channel starts to store text. |
| [Decoding](decoding-1440.png) | A running job for packets that arrived before their key. |
| [Compact list](list-320.png) and [compact conversation](conversation-320.png) | The same page at 320 pixels, one part at a time. |
| [List](list-zoom-200.png) and [conversation](conversation-zoom-200.png) at 200% zoom | The same page on a screen of 1440 by 1000 pixels. |

`tests/foundation/messages.spec.ts` creates these captures again in the ignored review cache, and checks each state for accessibility problems and sideways scrolling. Its answers come from a mock of the message service. The headless browser has no color emoji font, so one tapback appears as an empty box in the captures.

See the [feature reference](../features/messages.md) for behavior, and the [service guide](../../../backend/MESSAGES.md) for limits.
