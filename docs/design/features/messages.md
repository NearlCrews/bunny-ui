# Messages

Status: implemented for Meshtastic in M5b, with fictional data only. The [message workflow](../system/workflows.md#messages) owns the behavior, and the [service guide](../../../backend/MESSAGES.md) owns the limits and permissions.

The task is to read and answer the conversations of a mesh from any device, and to know what happened to a message. `Messages` is one of the four places. It loads on demand at `/messages` and `/messages/{conversationId}`.

## Layout

The panel shows either the list of conversations or one conversation, and `Back` leads to the list. A conversation uses the full height. The messages have their own scroll region, which the keyboard can reach. The composer stays below it. The map stays beside the panel on a wide screen.

## Reading

- The list shows each conversation with its last message, the time, and the number of new messages. Reactions are not shown as the last message. Several networks have a heading each.
- The first channel of a radio has no name of its own in Meshtastic, only a preset. It is shown as `LongFast (primary channel)`. The first line of a conversation says who can read what is written there.
- A conversation opens at its newest message. The line `New messages` marks where the person had read before. A message counts as read when the end of the conversation is visible on screen, not when the page opens in the background.
- The list follows new messages while the person is within 96 pixels of its end, and always after they send one. Nothing moves the list while a key, the wheel, or a finger moves it.
- The list takes the height that the rest of the page leaves. A field that grows takes its lines from the list, so neither the page nor the lower edge of the field moves.
- A person who scrolled further up stays where they are when a message arrives. The button below the list then says how many are new, such as `Go to 2 new messages`. Loading earlier messages keeps the message that was in view in place. Every page on the screen is read again after a change, so text that someone deleted does not stay in view. For a reader who scrolled up, that adds no older messages above the ones on the screen.
- A message that several sources received appears once. The line with its time opens `Heard by`, with the sources, their time, hops, and signal.
- `Verified sender` appears only for public-key encryption.
- A message without text says why: not stored, not received, deleted, or expired.
- A message that a job decoded later names the date, the revision of the key, and the job.

## Sending

- The label of the field names the conversation. The sending radio is a field only when there are several. The composer stops at the limit and always shows the count below the field. It counts bytes, because a radio does. When emoji or accented letters are in the text, the count says that some count as more than one.
- If nothing can be sent, a sentence next to the button says why. The draft can still be written.
- Each conversation keeps its draft while the person visits other pages. Signing out deletes the drafts.
- If the answer to a request is lost, the text stays, and the next attempt has the same request key. The message can leave only once. The same holds for a tapback, whose buttons also wait for the answer to the first press.
- `Reply` and the six tapbacks are in the details of the message. A tapback appears under the message that it answers. Each tapback has its own reception details, delivery state, and deletion action for administrators. A sender with message read and send permissions can cancel their own queued message or tapback.
- After an action, the keyboard stays on the same control. If the control is gone, it moves to the control that replaced it, to the text field, or to the message history.

| State | Shown as |
| --- | --- |
| In the queue | Waiting to be sent, with `Cancel message` |
| Transmitted | Sent |
| Confirmed by the target | Delivered |
| No answer from the target | Sent, not confirmed. It may still have arrived |
| Refused or too late | Not sent, with the reason |
| Connection lost while the message was leaving | May have been sent. BunnyUI does not send it again |

A channel message never shows `Delivered`.

## Storage and deletion

An administrator finds the storage of a channel under `Advanced: saving and deleting messages` in its conversation, and the storage of direct messages under `Advanced: stored messages and older packets` in the list. While a channel is not stored, a notice in the conversation offers it too. A review says who can read the text and for how long, before a channel starts to store it. Each deletion names what is removed, what stays, and that existing backups keep the text until they expire.

## Decoding older packets

`Advanced: stored messages and older packets` in the list has a form for one channel and a range of days. It says that decoding sends nothing and starts no rule. Each job shows how much it examined, decoded, and added, and can stop and continue. A short announcement names each change of a job.
