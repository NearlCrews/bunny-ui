# Messages

Status: implemented for Meshtastic, with fictional data only. The [message workflow](../system/workflows.md#messages) owns the behavior, and the [service guide](../../../backend/MESSAGES.md) owns the limits and permissions.

The task is to read, catch up on, and answer the conversations of a mesh from any device, and to know what happened to a message. `Messages` is one of the four places. It loads on demand at `/messages` and `/messages/{conversationId}`.

## Layout

- On wide screens (`>= 48rem`), `Messages` uses the wide panel with the conversation list beside the open conversation while keeping the top navigation bar and the live map beside the panel. Opening `/messages` without a selected conversation shows `Select a conversation` in the right pane.
- On narrow screens (`< 48rem`), both `/messages` and `/messages/{conversationId}` open at full sheet height and show one pane at a time, with `Back` leading from a conversation back to the list.
- The `Messages` link in the navigation bar shows the server's unread count badge when any conversation has unread messages, and hides the badge when the count is zero.
- The message history has its own scroll region, which the keyboard can reach. The catch-up bar and composer stay below it, using CSS Grid and Flex layout so a growing text field takes height from the scroll region without moving the panel or the lower edge of the field.

## Live updates

- The conversation list, open message pages, and the navigation unread count reload only on mount, explicit refresh or sign-in, an SSE `messages.changed` event, or a changed `snapshot.messages_cursor`. Non-message mesh events do not reload Messages.
- Available sending radios (`GET /senders`) reload only when `messages_cursor`, `transmissions_paused`, or a relevant Meshtastic source state changes.

## Reading and catching up

- The conversation list offers filters for `All`, `Unread`, `For you`, and `Direct`. In `All` and `For you`, conversations where the other person wrote last or replied to your message appear first under `For you`, followed by `Other conversations` (or grouped by network when several networks exist).
- Each conversation row shows a channel or direct icon, the title, relative time (refreshed every minute), tags (`Wrote to you last`, `Replied to your message`, `Channel` or `Direct`, `Not saving text`, and `Draft saved`), the latest message preview (never replaced by a draft), and the unread pill (`{N} new`, capped at `100+ new`). Reactions are not shown as the last message or counted as unread.
- When more conversations exist beyond the first page, `Load more conversations` loads the next page by cursor.
- `Mark all read` advances the read position across conversations up to the list's `max_sequence`, so messages that arrived after the list loaded stay unread.
- The first channel of a radio has no name of its own in Meshtastic, only a preset. It is shown as `LongFast (primary channel)`. The first line of a conversation says who can read what is written there.
- Opening an unread conversation requests `anchor=unread` and scrolls to the `New messages ({N}) since you last read` divider without marking messages read. Messages become read only when the reader reaches the real end of the conversation, sends a message, or presses `Mark read` (which sends `latest_sequence`).
- Opening a conversation with more than 50 unread messages loads the window around the first unread message and keeps the conversation unread until the reader pages through `Newer messages` or uses `Go to newest` to reach the real end, or presses `Mark read`.
- When another conversation has unread messages, `Next unread` in the thread header steps straight to it.
- Returning to a read conversation restores its saved scroll position unless it was already at the end.
- The list follows new messages while the person is at the real end (within 96 pixels of the bottom) and after they send a message. Sending a reaction does not scroll the list. Nothing moves the list while a key, the wheel, or a finger moves it.
- When a reader is viewing an older window (with newer messages unloaded), live changes refresh that window in place without moving the reader or joining the window with the newest page. `Go to newest` returns to the live end.
- Day dividers mark local calendar day boundaries, and consecutive incoming messages from the same sender within 5 minutes share one header.
- `Verified` appears outside collapsed details for public-key encryption, and `Decoded later` appears outside collapsed details for packets decoded by a job. Full timestamps, receptions, packet hex IDs, and decoding details open from `Details`.
- A message without text says why: not saved, not received, deleted, or expired.

## Sending and delivery

- The composer uses one calm row with a `+` popover (emoji, quick replies, and `@` mentions), an auto-growing field that normalizes pasted line endings and tabs, and a primary `Send` button (`Enter` sends on fine-pointer desktop; `Shift+Enter` adds a line; touch keyboards keep `Enter` as a newline).
- The sending radio button appears only when several radios exist (or when an interrupted attempt used a radio that is now unavailable). The byte counter stays quiet below half the limit, shows remaining bytes past half, and explains when full.
- Each conversation keeps its draft while the person visits other pages. Signing out deletes the drafts.
- If the answer to a request is lost, the text stays with a retry banner, and the next attempt reuses the same request key so the message can leave only once.
- Message actions (`React`, `Reply`, `Copy`, `Details`) live in one keyboard toolbar per message without shifting message heights. Reactions group by emoji with counts, a marker for your own reactions, a 6-emoji and custom 16-byte tray, and a `Who reacted` drawer. Own reactions that were refused or expired appear in their own `Not sent` group so the same emoji can be sent again.
- `Cancel` appears only when the server reports `can_cancel` for the current account and waiting command.
- `What happened` expands a chronological trace of queue, pacing, handoff, radio and gateway evidence, RF receptions, and any error code.
- `Edit and send again` loads a refused, expired, or canceled message back into the composer with a calm notice. `Send again as new` on `no_confirmation` or `unknown` first warns that the other radio may already have received the message, then loads it with a duplicate-risk notice.

| State | Shown as | Tone and notes |
| --- | --- | --- |
| In the queue | Waiting to be sent | Neutral, with pacing countdown and `Cancel` when `can_cancel` is true |
| Handed to radio without transmission proof | Handed to radio | Calm neutral; on a channel, explains that no other radio reported hearing it so BunnyUI cannot tell whether it went out |
| Transmission observed | Sent | Neutral; names hearing sources on channels or confirmation wait on direct messages |
| Confirmed by the target | Delivered | Neutral; direct messages only |
| No answer from the target | Sent, not confirmed | Attention; offers `Send again as new` with duplicate warning |
| Refused by queue or radio | Not sent | Danger; two-sentence cause and next step for every refusal and firmware routing error code, plus `Edit and send again` |
| Expired before dispatch | Not sent | Danger; explains 10-minute expiry and offers `Edit and send again` |
| Connection lost while leaving | May have been sent | Attention; explains BunnyUI does not resend automatically and offers `Send again as new` with duplicate warning |
| Canceled before leaving | Canceled | Neutral; offers `Edit and send again` |

A channel message never shows `Delivered`.

## Storage and deletion

An administrator finds the storage of a channel under `Advanced: saving and deleting messages` in its conversation, and the storage of direct messages under `Advanced: stored messages and older packets` in the list. While a channel is not stored, a notice in the conversation offers it too. A review says who can read the text and for how long, before a channel starts to store it. Each deletion names what is removed, what stays, and that existing backups keep the text until they expire.

## Decoding older packets

`Advanced: stored messages and older packets` in the list has a form for one channel and a range of days. It says that decoding sends nothing and starts no rule. Each job shows how much it examined, decoded, and added, and can stop and continue. A short announcement names each change of a job.
