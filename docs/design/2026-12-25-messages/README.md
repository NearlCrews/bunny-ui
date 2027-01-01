# Messages design reference

Status: updated interface under owned synthetic verification. All names, nodes, and messages are fictional.

| Capture | Shows |
| --- | --- |
| [Channel](channel-1440.png) | Wide desktop split view with the conversation list beside a channel anchored at its unread divider and catch-up bar. |
| [States](states-1440.png) | Every delivery state of a direct message, including `Handed to radio`, refusal explanations, retry actions, an expired text, and a conflicting copy. |
| [Decoded message](decoded-1440.png) | A channel message that a job decoded later, with its details drawer open. |
| [Storage review](store-1440.png) | The review before a channel starts to store text. |
| [Decoding](decoding-1440.png) | A running job for packets that arrived before their key. |
| [Compact list](list-320.png) and [compact conversation](conversation-320.png) | The same page at 320 pixels, full sheet height, one pane at a time. |
| [List](list-zoom-200.png) and [conversation](conversation-zoom-200.png) at 200% zoom | The same page on a screen of 1440 by 1000 pixels. |

`tests/foundation/messages.spec.ts` and `tests/foundation/messages-catchup-delivery.spec.ts` generate captures in the ignored review cache and check each state for accessibility problems and sideways scrolling. Their answers come from a mock of the message service.

See the [feature reference](../features/messages.md) for behavior, and the [service guide](../../../backend/MESSAGES.md) for limits.
