# Messages

Status: implemented for Meshtastic, with fictional data only. The [message workflow](../system/workflows.md#messages) owns the behavior, and the [service guide](../../../backend/MESSAGES.md) owns the limits and permissions.

The task is to read, catch up on, and answer the conversations of a mesh from any device, and to know what happened to a message. `Messages` is one of the four places. It loads on demand at `/messages` and `/messages/{conversationId}`.

## Layout

- On wide screens (`>= 48rem`), `Messages` uses the wide panel with the conversation list beside the open conversation while keeping the top navigation bar and the live map beside the panel. Opening `/messages` without a selected conversation shows `Select a conversation` in the right pane.
- The handle at the edge of the panel, `Width of the message panel`, makes the panel wider and always leaves 20rem of map. It follows a drag, a click, and the arrow keys. `Home` and a double click go back to the normal width. This browser keeps the choice. Also in the widest panel, a line of a message has at most about 70 characters.
- On narrow screens (`< 48rem`), both `/messages` and `/messages/{conversationId}` open at full sheet height and show one pane at a time, with `Back` leading from a conversation back to the list.
- The `Messages` link in the navigation bar shows the server's unread count badge when any conversation has unread messages, and hides the badge when the count is zero.
- The message history has its own scroll region, which the keyboard can reach. The catch-up bar and composer stay below it, using CSS Grid and Flex layout so a growing text field takes height from the scroll region without moving the panel or the lower edge of the field.

## Live updates

- The conversation list, open message pages, and the navigation unread count reload only on mount, explicit refresh or sign-in, an SSE `messages.changed` event, or a changed `snapshot.messages_cursor`. Non-message mesh events do not reload Messages.
- Available sending radios (`GET /senders`) reload only when `messages_cursor`, `transmissions_paused`, or a relevant Meshtastic source state changes.

## Reading and catching up

- The conversation list has the filters `All`, `Unread`, and `For you`, with a count only above 0. `For you` holds the conversations with replies to you, and the direct ones in which the other person wrote last and something is unread. With several networks, the list has one group for each network.
- Each conversation row has two lines: a channel or direct icon, the title, and the relative time (refreshed every minute), then the latest message (never replaced by a draft) and the number of unread messages, up to `100+`. A third line appears only for `Draft saved`, `Not saving text`, and, under `For you`, the replies to you. Reactions are not shown as the last message or counted as unread.
- When more conversations exist beyond the first page, `Load more conversations` loads the next page by cursor.
- `Mark all read` stands with the `Unread` filter, and with `For you` while replies wait there. It advances the read position across conversations up to the list's `max_sequence`, so messages that arrived after the list loaded stay unread.
- A reply to you is a received message that answers one of your messages or mentions one of your radios. The button `{N} replies to you` above the text field goes to the oldest one that you did not review. A reply that stays on the screen for a second counts as reviewed. The button lies over the end of the list, without taking room from it. This position belongs to the account, moves only forward, and does not depend on the read position, so a reply still waits after its conversation was read. `Mark read` and `Mark all read` move it too.
- The first channel of a radio has no name of its own in Meshtastic, only a preset. It is shown as `LongFast (primary channel)`. The heading of a conversation says who can read what is written there.
- Opening an unread conversation requests `anchor=unread` and scrolls to the `New messages` divider. If all unread messages fit on screen and the real end is visible once anchoring settles, the conversation is marked read while the `New messages` divider stays visible until you leave. When unread messages extend past the visible area or newer pages remain unloaded, the conversation stays unread until the reader scrolls to the real end, sends a message, or presses `Mark read` (which sends `latest_sequence`).
- Opening a conversation with more than 50 unread messages loads the window around the first unread message and keeps the conversation unread until the reader pages through `Newer messages` or uses `Go to newest` to reach the real end, or presses `Mark read`.
- When another conversation has unread messages, `Next unread` in the thread header steps straight to it. Below 30rem it shows only `Next`, so that it fits beside the title, and keeps its name for screen readers. `Search this conversation` opens scoped search in the list pane.
- Returning to a read conversation restores its saved scroll position only when a single page was loaded and the reader was not already at the end; otherwise it opens at the end.
- The list follows new messages while the person is at the real end (within 96 pixels of the bottom) and after they send a message. Sending a reaction does not scroll the list. Nothing moves the list while a key, the wheel, or a finger moves it. When something above or below the list takes room, a list at its end stays there. Only a movement of the list itself leaves the end.
- When a reader is viewing an older window (with newer messages unloaded), live changes refresh that window in place without moving the reader or joining the window with the newest page. `Go to newest`, a round button with an arrow over the end of the list, returns to the live end. It shows only while the list is away from its end, and a list at its end always shows its last message in full.
- Day dividers mark local calendar day boundaries, and consecutive incoming messages from the same sender within 5 minutes share one circle and one name.
- `Verified` appears outside collapsed details for public-key encryption, and `Decoded later` appears outside collapsed details for packets decoded by a job. Full timestamps, receptions, packet hex IDs, and decoding details open from `Details`.
- A message without text says why: not saved, not received, deleted, or expired.

## A message

- A message from another radio is a bubble at the left with a circle that holds the short name of the radio. Without one, it holds the first letters of its name, or the end of its ID. The last four digits of the ID choose one of six [circle colors](../system/foundations.md#color-and-emphasis), so a radio keeps its color, and two radios can have the same one. The circle is an addition: the name always stands above the bubble. Your own messages are at the right, without a circle.
- A message that answers you or mentions your radio has a mark at its left edge, and the text `To you` for screen readers.
- A mention arrives as the ID of a radio. The page shows the name that is known in the same mesh. What is stored, copied, sent, and searched keeps the ID.
- The line below the bubble says how the message arrived, and when: `2 hops · 5.5 dB`, or `direct` without a hop. A fact that no radio reported is left out.
- The line uses the live radio reception with the fewest hops, and of those the strongest. Only such a reception has a strength, with four bars by the same scale as the links on the map. MQTT shows `MQTT` and no strength, and a copy that a radio had stored shows nothing.
- With hops, the strength is that of the last radio that passed the message on, and not of its sender. `Details` and the text for screen readers say so. The bars are hidden from screen readers, because the number beside them says the same.
- The actions stand in this line at the other side of the bubble, so they never cover text and nothing moves when they appear.

## Sending and delivery

- The text field starts with two lines and grows, in one frame with the `+` popover (emoji, quick replies, and `@` mentions), what is left, and the primary `Send` button. A low window starts with one line. The field normalizes pasted line endings and tabs. `Enter` sends on fine-pointer desktop, `Shift+Enter` adds a line, and touch keyboards keep `Enter` as a newline. The focus, an error, and a full message show at the frame.
- The sending radio button appears only when several radios exist (or when an interrupted attempt used a radio that is now unavailable). `{N} left` always shows the bytes that still fit, and a full message is explained below the field.
- Each conversation keeps its draft while the person visits other pages. Signing out deletes the drafts.
- If the answer to a request is lost, the text stays with a retry banner, and the next attempt reuses the same request key so the message can leave only once.
- Message actions (`React`, `Reply`, `Copy`, `Details`) live in one keyboard toolbar per message without shifting message heights. Reactions group by emoji with counts, a marker for your own reactions, a 6-emoji and custom 16-byte tray, and a `Who reacted` drawer. Own reactions that were refused or expired appear in their own `Not sent` group so the same emoji can be sent again.
- `Cancel` appears on waiting messages and reactions only when the server reports `can_cancel` for the current account and waiting command.
- Normal deliveries (`dispatched`, `sent`, and `delivered`) stay quiet with only the short status in the time line; opening `Details` shows the delivery explanation and the chronological `What happened` steps in one click.
- Outgoing messages that need attention or action (`waiting`, `no_confirmation`, `refused`, `unknown`, `expired`, and `canceled`) show an inline status row below the message with any retry or cancel action and a `What happened` trace drawer.
- `Edit and send again` loads a refused, expired, or canceled message back into the composer with a calm notice. `Send again as new` on `no_confirmation` or `unknown` first warns that the other radio may already have received the message, then loads it with a duplicate-risk notice.

| State | Shown as | Tone and notes |
| --- | --- | --- |
| In the queue | Waiting to be sent | Neutral inline row with pacing countdown, `What happened`, and `Cancel` when `can_cancel` is true |
| Handed to radio without transmission proof | Handed to radio | Quiet time-line status; `Details` shows the calm explanation (on a channel, that no other radio reported hearing it so BunnyUI cannot tell whether it went out) and `What happened` steps |
| Transmission observed | Sent | Quiet time-line status; `Details` names hearing sources on channels or confirmation wait on direct messages plus `What happened` steps |
| Confirmed by the target | Delivered | Quiet time-line status; direct messages only; `Details` shows the confirmation trace |
| No answer from the target | Sent, not confirmed | Attention; offers `Send again as new` with duplicate warning |
| Refused by queue or radio | Not sent | Danger; two-sentence cause and next step for every refusal and firmware routing error code, plus `Edit and send again` |
| Expired before dispatch | Not sent | Danger; explains 10-minute expiry and offers `Edit and send again` |
| Connection lost while leaving | May have been sent | Attention; explains BunnyUI does not resend automatically and offers `Send again as new` with duplicate warning |
| Canceled before leaving | Canceled | Neutral; offers `Edit and send again` |

A channel message never shows `Delivered`.

## Storage and deletion

An administrator finds the storage of a channel under `Advanced: saving and deleting messages` in its conversation, and the storage of direct messages under `Advanced: stored messages and older packets` in the list. Channels store text by default. While a channel does not, a notice in the conversation offers it. A review says who can read the text before a channel starts to store it again. [Saved messages](message-text-retention.md) in Settings sets how long text is kept. Each deletion names what is removed, what stays, and that existing backups keep the text until they expire.

## Decoding older packets

`Advanced: stored messages and older packets` in the list has a form for one channel and a range of days. It says that decoding sends nothing and starts no rule. Each job shows how much it examined, decoded, and added, and can stop and continue. A short announcement names each change of a job.
