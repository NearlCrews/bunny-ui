# Use messages and rules

## Send a message

Open **Messages** and select a Meshtastic channel or direct conversation. To start a direct conversation, use **Write to one radio**, select the destination, and choose **Open conversation**. You can also open a radio from the map and select **Message** if that action is available.

Check the sending radio under **Send from** if several can send. Type your message, then select **Send**. A channel message requires a connected sending radio with that channel. A direct message also requires the recipient's public key. The message history shows delivery evidence. **Sent** means the transmission was observed. **Delivered** means the direct recipient confirmed it. **Sent, not confirmed** means there was no confirmation in time.

### Choose what BunnyUI saves

- For a channel, open **Advanced: saving and deleting messages** in its conversation. Use **Save messages** to start keeping channel text there. Channel text saving starts off.
- For direct messages to or from your own radios, open **Advanced: stored messages and older packets** on the Messages list. Use **Save direct messages** for that mesh. Eligible direct messages are saved by default.
- Saved text is kept for 30 days. Turning saving off affects future messages. The same menus let you delete text that was already stored. Existing backups can still hold previously saved text.

Check the channel before you send. People who share a channel can receive its messages. To stop a waiting message, choose **Cancel message** in the conversation. [Message storage and delivery reference](../../backend/MESSAGES.md#sending)

## Preview and turn on a rule

1. Open **Settings → Advanced: expert views, rules, and sharing → Rules**, then **New rule**. Choose a starting point and review the mesh group, trigger, conditions, and action it uses.
2. For a rule that sends, choose the sending radio and set **Run at most** to control how often it can run. Select **Save rule**.
3. From the rule's page, open **Preview** and select **Run preview**. A scheduled preview shows the next five times. For event-driven rules, enter the sample values the preview requests. A preview is a dry run.
4. Return to the rule, switch on **Run this rule**, and read the turn-on review. Confirm **Turn on** when you are ready. Some actions use airtime through a connected radio.
5. Open **Activity** to see what ran, what was skipped, and why. If you edit a running rule, activate its saved changes with **Run saved changes**. The previous version runs until then.

[Back to the user guide](README.md) · [Rule behavior and limits](../../backend/RULES.md)
