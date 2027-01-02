# Use messages and rules

## Catch up and read messages

Open **Messages** to see your Meshtastic channels and direct conversations. On wide screens, the conversation list stays beside the open conversation. The **Messages** menu item shows a badge with your unread count whenever unread messages are waiting.

- Use **All**, **Unread**, and **For you** to filter the list. **For you** shows the conversations with replies to you, and the direct ones with something new from the other person.
- Open an unread conversation to start at the **New messages** divider instead of jumping past unread text. If every unread message fits on screen, the conversation is marked read once the view settles while the **New messages** divider stays visible until you leave. Longer unread conversations stay unread until you scroll to the real end, send a message, or select **Mark read**.
- Use **Next unread** in a conversation header to jump to the next unread conversation. On a phone, it says **Next**. To mark everything currently listed as read, select the **Unread** filter and then **Mark all read**. It is also under **For you** while replies wait.
- On a wide screen, drag the edge between the messages and the map to change the width. Double-click it to go back to the normal width.

## Find replies to you

A reply to you answers one of your messages or mentions one of your radios. It has a mark at its left edge. When replies wait, **1 reply to you** or a higher number stands above the text field. Select it to go to the oldest one, and again for the next one. A reply that you had on your screen for a second no longer counts, and neither does one in a conversation that you marked as read. Replies that you read only in a phone app still count here.

## Follow a reply chain

A reply shows the message it answers. Select that quote to go to the message, and **Return to reply** to come back.

A message with answers says how many, such as **2 replies**. Select that to read only this exchange, and **Show all** to see the complete conversation again.

## See how well a message was heard

The line below a message from another radio says how it reached you:

- **direct**: your radio heard the sender itself. **2 hops**: two other radios passed the message on.
- **5.5 dB** and the bars: how clearly your radio heard it, where a higher number is better. With hops, this is the signal of the last radio that passed the message on, and not of the sender.
- **MQTT**: the message came over the internet, so there is no signal to show.

BunnyUI leaves out what your radio did not report. Select **Details** for every reception of the message.

## React, reply, and copy

Point at a message for **React**, **Reply**, **Copy**, and **Details**. On a touch screen, tap the actions button on the message first. A reaction is sent over the mesh like any other message. Select a reaction to see who sent it.

## Search messages

1. Select **Search** above the conversation list, or **Search this conversation** in an open one.
2. Enter words, a person, a date, or a conversation. You can combine them.
3. Select a match to open it in its conversation, then use **Prev** and **Next** for the others. **Back to results** returns to the list.

Your server runs the search on the text that it saved. Text that expired, was deleted, or arrived on a channel without saving cannot be found. A search for the name of a mentioned radio does not find the mention, because the message holds the ID of the radio. The results name the channels that do not save text.

## Send a message

Select a Meshtastic channel or direct conversation, or use **Write to one radio** to open a direct conversation. You can also open a radio from the map and select **Message** if that action is available.

If several radios can send in this conversation, select **From <radio>** below the field to switch radios. Type your message, use **+** for emoji, quick replies, or mentions, and select **Send** (or press **Enter** on desktop; **Shift+Enter** adds a line). A channel message requires a connected sending radio with that channel. A direct message also requires the recipient's public key.

The line below each sent message shows what BunnyUI actually observed:

- **Waiting to be sent**: queued in BunnyUI, with an estimate of when radio pacing allows it to leave. Select **Cancel** if you are allowed to cancel it before dispatch.
- **Handed to radio**: BunnyUI gave the message to the radio, and no other radio has reported hearing it yet. With a single radio on a channel, this is the normal outcome.
- **Sent**: another radio or transmit report observed the transmission.
- **Delivered**: the direct recipient confirmed receipt.
- **Sent, not confirmed**: the direct recipient did not confirm within 2 minutes, though the message may still have arrived.
- **Not sent**: refused by the queue, the radio, or expired after 10 minutes, with a plain explanation of what happened and what to do next. Select **Edit and send again** to revise and retry.
- **May have been sent**: the connection to the radio ended while the message was leaving, so BunnyUI does not send it again automatically.

For normal deliveries (**Handed to radio**, **Sent**, and **Delivered**), only the short status appears on the time line; select **Details** on the message to see the full explanation and step-by-step **What happened** timeline. For waiting, unconfirmed, refused, expired, unknown, or canceled messages, select **What happened** below the message to inspect its timeline and any firmware error code. For **Sent, not confirmed** or **May have been sent**, **Send again as new** warns that the recipient may see a duplicate before loading the text into the composer.

### Choose what BunnyUI saves

- For a channel, open **Advanced: saving and deleting messages** in its conversation. Channel text is saved by default. Use **Stop saving messages** if you do not want that.
- For direct messages to or from your own radios, open **Advanced: stored messages and older packets** on the Messages list. Use **Save direct messages** for that mesh. Eligible direct messages are saved by default.
- **Settings → Saved messages** shows how long BunnyUI keeps saved text. The default is 30 days, and an administrator can choose up to 90. A shorter time deletes older text for good.
- Turning saving off affects future messages. The same menus let you delete text that was already stored. Existing backups can still hold previously saved text.

Check the channel before you send. People who share a channel can receive its messages. [Message storage and delivery reference](../../backend/MESSAGES.md#sending)

## Preview and turn on a rule

1. Open **Settings → Advanced: expert views, rules, and sharing → Rules**, then **New rule**. Choose a starting point and review the mesh group, trigger, conditions, and action it uses.
2. For a rule that sends, choose the sending radio and set **Run at most** to control how often it can run. Select **Save rule**.
3. From the rule's page, open **Preview** and select **Run preview**. A scheduled preview shows the next five times. For event-driven rules, enter the sample values the preview requests. A preview is a dry run.
4. Return to the rule, switch on **Run this rule**, and read the turn-on review. Confirm **Turn on** when you are ready. Some actions use airtime through a connected radio.
5. Open **Activity** to see what ran, what was skipped, and why. If you edit a running rule, activate its saved changes with **Run saved changes**. The previous version runs until then.

[Back to the user guide](README.md) · [Rule behavior and limits](../../backend/RULES.md)
