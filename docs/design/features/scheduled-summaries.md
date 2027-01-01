# Scheduled summaries

Status: approved by the owner on December 25, 2026, and revised the same day after a review of the remaining milestones. The handoff tracks implementation of this design. Summaries are milestone 6b, and phone access with push is milestone 6c. Both follow milestone 6 and come before cutover. The [decisions](#decisions) change the data policy for summaries only. The 6b brief and the 6c brief hold the acceptance lists and the steps that need the owner.

The task is to ask once, in ordinary words, for a regular summary of conversations or of the mesh, and to read it later without opening every channel. For example:

- "Send me a daily summary of LongFast and Michigan."
- "Every 6 hours send me a summary of my DMs."
- "Send me a weekly summary of the mesh health."

This extends the saved briefings in [Mesh analysis](mesh-analysis.md#saved-briefings-and-rule-drafts).

## From a sentence to a schedule

1. The person writes a request.
2. BunnyUI matches the request with the real conversations on this computer, before anything leaves. Each known channel, conversation, or person becomes a placeholder such as `Conversation-1`. A word that matches nothing stays as typed.
3. The person sees the exact text that would leave. The model reads it once and returns a form: placeholders, how often, the time, and any wish about the content, such as "only what needs an answer". It receives no list of conversations and no real name.
4. BunnyUI turns the placeholders back into conversations. It never guesses: an unknown word such as "LogFast" shows `Did you mean LongFast?`, and a name that fits channels in two networks asks which one.
5. The person reviews the form, sees what would be sent and the estimated monthly cost, and turns the summary on.

The matching comes first because the outbound filter of milestone 6 removes every known channel name. A request that went out unmatched would arrive as "LongFast and [removed]".

After that, the schedule is ordinary data. The model does not decide when a summary runs or what it can read. The same form can be filled in without a model and edited later.

| Request | Covers | Runs |
| --- | --- | --- |
| Daily summary of LongFast and Michigan | Two channels | Every day at a chosen time, 08:00 if none was named |
| Every 6 hours, my DMs | All direct conversations of the owner's radios | Every 6 hours |
| Weekly, mesh health | Calculated facts, without messages | Every Monday at a chosen time |

The shortest interval is one hour. A request can cover up to 20 conversations. `All direct conversations` considers shared conversations with the oldest pending messages first. It includes messages from conversations beyond that limit in its omission count. The form takes the time zone from the browser, shows it, and stores its IANA name.

## What a summary contains

A conversation summary has a short overview, topics, questions that seem to be waiting for an answer, and links to the messages behind each point. It always states the period, the number of messages covered, and the number left out, by reason: `not stored`, `too many`, or `could not be made safe to send`. Each conversation has its own section with its own links.

A mesh health summary uses the calculated facts of milestone 6: nodes that appeared or went quiet, changes in signal and traffic, power, source gaps, and coverage. It follows the same rules for evidence as an answer in `Ask mesh`.

The model returns labels such as `M12` for messages, and BunnyUI turns them into links and present names. It checks that every label refers to a message that the run covered. The text is still written by a model and can be wrong, and the page says so.

## What leaves BunnyUI

| Summary | Sent to the model provider |
| --- | --- |
| Mesh health | Calculated facts with aliases, as milestone 6 permits today |
| Channels | The stored text of the messages in the period, with aliases for senders |
| Direct messages | The same, for private conversations |

Milestone 6 sends no message text, and that stays true for `Ask mesh`. The owner permits the second and third rows for scheduled summaries only, with these limits:

- Sharing is off. An administrator turns it on for each channel, and for the direct messages of each network. A new channel or network is never included automatically.
- An incoming message is shared only if it first arrived while sharing was on. Outgoing text uses the time of the radio's transmission report. If BunnyUI has only the recipient's acknowledgment, sharing must have stayed on from dispatch through that acknowledgment. Turning sharing on again does not add the gap.
- The switch is separate from storing text. A channel whose text is not stored cannot be summarized. Channel storage is on by default. After someone turns it on again, a channel summary starts with the messages that arrive from then on.
- Known names, node IDs, keys, and coordinates in the text are replaced with aliases or removed. This is not complete. People write names, places, and phone numbers in ways that no filter finds. The review before turning sharing on says this in plain words.
- Each message is filtered and checked alone. A message that still holds a known name or identifier is left out and counted, and the run continues. The check of the complete payload stays as the last gate.
- Other people wrote these messages and have not agreed to this. The review for direct messages says so.
- Every request refuses providers that keep or train on data, with the same settings as milestone 6.
- The exact payload can be previewed.

### Text from strangers

Anyone with a channel key can send as any node, and the default key is public. A message is untrusted text, and someone can write "ignore your instructions" on a public channel. These rules follow:

- The model has no tools during a summary, and no summary can start an action, change a rule, or transmit.
- Direct messages and channels never share a request. One hostile channel message cannot steer the section of another conversation.
- A request divides its space between its conversations, and one sender gets at most a quarter of a conversation's share. A flood by one sender cannot push the others out.
- A literal alias in a message, such as the text `Node-2`, is removed before aliases are given, so that it cannot show the real name of another node.
- Addresses, hosts, links, and phone-like numbers are removed from the answer, not only from the request. The answer is shown as plain text.
- Every conversation section starts with the fixed line `People on the mesh wrote this. BunnyUI did not check it.`
- Senders are named as claimed. Only a message with public-key verification carries the existing `Verified sender` mark.
- Nothing from the model enters a notice, a title, a push, or an audit record.

## Who owns a summary

A schedule belongs to the owner account, or to the API credential that made it. It never belongs to a browser session, so signing out does not stop it.

- For the owner account, each run checks that the account exists and that the switches are still on.
- For a credential, each run checks its present scopes and expiry. A revoked credential or a missing scope turns its schedules off with a reason. Its stored summaries become unreadable at once, and retention deletes them.

| Action | Permission |
| --- | --- |
| Create, edit, or turn on a summary | `analysis:use`, `analysis:cloud`, and `observe:read`, and `messages:read` if it covers messages |
| Read a summary | `analysis:use` and `observe:read`, and `messages:read` if it covers messages |
| Permit sharing of a channel or of direct messages, and set the monthly limit | `admin` and `messages:read` |

Notices are fixed sentences without a name, a channel, or a period: `A summary is ready`, `A summary was turned off`, and `The summary limit is reached`. Only a caller with `analysis:use` sees them. Reading the summary closes the first one. Several ready summaries give one notice with a count.

The audit log records the sharing switches, the monthly limit, turning a summary on or off, its deletion, and adding or removing a push device. Each entry holds the actor, the action, an ID, and the result, and never text.

## Running

- The app owns the schedules and expires summary content and history. Only the app may read stored message text. It claims a due schedule with a row lock, so that several app processes run it once. It uses the schedule functions of the [rules](automation-rules.md), which handle time zones and daylight-saving changes. The connectors send the prepared text, because only they can open the provider key.
- A run covers the messages stored since the last run, by the storage order of each conversation, as the unread count does. A message that arrives late with an earlier time is therefore not lost. The first run covers one interval back. No run covers more than 7 days.
- Live messages, messages that a source delivered late, and outgoing messages with evidence of transmission count. Retained, cached, imported, and later decoded messages are excluded. A tapback is a count on its message, and a period with only tapbacks is `Nothing new`. A reply names the label of its message when the run covers it.
- With no eligible new messages, no request goes to the model, and no notice appears. The history shows `Nothing new`. If every eligible message was omitted, the run records `Incomplete` and the omission counts.
- A run can send up to six requests, one per conversation. When a conversation exceeds the message limit, the sample is spread over the period and gives different senders room. The run counts omitted messages. If a run sends only some requests, it keeps their coverage and validated results. The next run can pick up conversations whose requests stayed local.
- Summaries run one at a time and never take a place from a question in `Ask mesh`.
- If BunnyUI was off at the scheduled time, it makes one summary for the whole missed period when it returns, after the sources have had 10 minutes to deliver stored messages. This differs from a schedule that transmits, which never makes up for a missed time. A summary transmits nothing.
- A clock that steps back pauses summaries, as it pauses rules. After a restore, every summary is off until someone turns it on, and open runs end.

A run ends in one of three groups:

| Group | Causes | Effect |
| --- | --- | --- |
| Waiting | Limited storage, a spent budget, a provider that is off or cannot be reached before sending, or too many runs | Not counted as a failure. The next run covers the period |
| Stopped | A removed permission, sharing switch, or storage switch | The summary turns off and names the reason |
| Failed | A refused or invalid answer, or an unknown outcome | Counted. Three in a row turn the summary off with a notice |

A request with an unknown outcome is never sent twice. A failed run repeats once, as a new run with its own reservation, only when the failure is known to have cost nothing.

## Delivery

Each summary appears on the `Summaries` page, with a notice in Attention. That is all of milestone 6b.

### Phone push, milestone 6c

A person can turn on phone push for each summary and each device.

- A push says only that a summary is ready. It contains no summary text, name, channel, or count, because it passes through the push service of the browser vendor and can appear on a locked screen. Its encrypted part carries at most a random run ID, and tapping it opens that summary after sign-in.
- An empty period sends no push. A summary that is late after downtime sends one.
- A failed push never repeats the summary or its cost. The summary is still on the page. A subscription that the push service reports as gone is removed.
- The person can name, test, and remove each device. A denied browser permission is explained.
- A device belongs to a browser session. Signing out, revoking the session, owner recovery, and a restore remove it. At most 10 devices exist.
- The first version has no quiet hours. The form says that the phone's own settings silence a push.

Push has requirements that BunnyUI does not meet yet:

| Requirement | Present state |
| --- | --- |
| HTTPS, because browsers allow a service worker only in a [secure context](https://developer.mozilla.org/en-US/docs/Web/Security/Defenses/Secure_Contexts) | The app runs on this computer only. The owner chose Tailscale Serve for HTTPS. The host has Tailscale with HTTPS certificates enabled, and Serve is not in use. The fixture tool cannot set a public origin, so 6c adds a supported option for it |
| A service worker and a web app manifest | Neither exists, and the app serves only `/assets` and the page. 6c adds exact routes for both. The service worker handles push only, has no fetch handler, and caches nothing |
| Application icons | The final vector mark and icons of the Relay Rabbit logo are not prepared. 6c prepares them |
| On iPhone and iPad, version 16.4 or later and the app [added to the Home Screen](https://webkit.org/blog/13878/web-push-for-web-apps-on-ios-and-ipados/) | Setup explains this step. No Apple developer account is needed |
| A signing key for push | The connectors create it, seal it, and publish only its public part. Replacing it removes every device, and the page says so |
| Outgoing requests to push services | Only the connectors send. An address must be HTTPS on port 443 with a listed vendor host, checked when it is saved and before each push. Numeric addresses, user names in the address, other ports, and redirects are refused |

The address and keys of a subscription are secrets and are sealed. The vendor still learns the time of each push and the address of this host. The contact in the signature is neutral, and never the owner's email or the tailnet name.

HTTPS uses Tailscale Serve, which only devices in the owner's tailnet can reach. Tailscale Funnel, which publishes to the internet, is not used. The setup follows the [deployment guide](../../../deploy/README.md#https-through-a-trusted-proxy): one exact public origin, plain HTTP off, and only the local proxy trusted. With one origin, every browser uses the tailnet name, also on this computer. Milestone 7a reuses this option and adds restarts, backups, and unattended operation.

A push arrives through the vendor's service even when Tailscale is off on the phone. Opening the summary needs Tailscale on.

Email and delivery over the mesh are not planned. Email would send the summary text to another service. A mesh message is a real transmission with a 200-byte limit and uses shared airtime.

## Cost and limits

These are estimates with the OpenRouter prices read on December 25, 2026: 2 USD for a million input tokens and 10 USD for a million output tokens, for Claude Sonnet 5.6 and GPT-6.2 Sol. A channel has 200 messages a day. The first three rows assume 40 tokens for a message, 1,000 tokens of instructions, and 500 tokens of answer. The fourth row adds 30 tokens for the label, sender, and time of each message and assumes 1,500 tokens of answer.

| Summary | One run | 30 days |
| --- | ---: | ---: |
| Daily, one channel | 0.023 USD | 0.69 USD |
| Every 6 hours, one channel | 0.011 USD | 1.32 USD |
| Hourly, one channel | 0.008 USD | 5.52 USD |
| Daily, one channel, with the larger assumptions | 0.045 USD | 1.35 USD |
| Mesh health, as one question of milestone 6 | 0.12 USD | 0.51 USD weekly, or 3.60 USD daily |

- Summaries have their own limit of 5 USD a month, separate from the limit for `Ask mesh`. Each spending row records its purpose, and each purpose is checked against its own limit. Reading a request counts in the summary limit.
- 5 USD covers a few daily summaries. It does not cover one hourly summary of a busy channel, or a daily mesh health summary beside others.
- The form shows the monthly estimate, and refuses to turn on a summary whose estimate passes what is left.
- BunnyUI reserves the calculated highest cost of a run before its first request, not the fixed amount of a question. At the limit, summaries wait and a notice says so.
- The owner approved up to 10 USD for the milestone 6b model evaluation with fictional messages. The 25 USD approved for milestone 6 was a separate budget.

## Storage and deletion

- A conversation summary is treated as message text. It needs `messages:read`, and never enters events, logs, exports, or audit records. Backups contain stored summaries as they contain stored text.
- A conversation summary expires when the oldest message it covers reaches the configured message text retention limit. The app deletes the payload, reply, and summary text during maintenance and keeps the history of times, counts, and outcomes for 90 days.
- Each run stores the ID of every message whose text entered a payload. The transaction that deletes a message's text also deletes each summary, payload, and reply that names the message, cancels its active run, and drops a request that has not left. A reply that arrives later is discarded, and its cost is kept. The history shows `Deleted with its messages`, and the next run does not cover the period again.
- That function is the one path for every deletion of text. The deletion of one node's positions and messages, which milestone 7a builds, uses it too.
- BunnyUI cannot withdraw what a provider already received, and the deletion review says so.
- A mesh health summary is kept for 90 days, like an analysis thread.

## Interface and API

The page is `/summaries`, with `/summaries/{id}` for one summary and its history. `Ask mesh` and `Messages` link to it, and the primary navigation does not change. The page loads on demand.

Its states are: no summaries, provider not set up, channel not stored, sharing off, waiting, nothing new, incomplete, stopped with its reason, deleted with its messages, and expired. The first version has no export.

| Request | Permission |
| --- | --- |
| `GET` and `POST /api/v1/summaries`, and `PUT` and `DELETE /api/v1/summaries/{id}` with a saved revision | As in the table under [Who owns a summary](#who-owns-a-summary) |
| `POST /api/v1/summaries/read-request` and `/api/v1/summaries/preview` | The same as creating one. Neither stores anything |
| `POST /api/v1/summaries/{id}/enable` and `/disable` | The same as creating one |
| `GET /api/v1/summaries/{id}/runs` and `/runs/{run_id}/payloads` | The same as reading one |
| `PUT /api/v1/conversations/{id}/sharing` and `/api/v1/message-policies/{network_id}/sharing` | `admin` and `messages:read` |
| `GET`, `POST`, and `DELETE` for push devices, the public push key, and a test push, in milestone 6c | `analysis:use` |

## What it reuses from milestone 6

Reused as they are: the provider settings, the sealed provider key and its sender, the one ledger of spending, the outbound filter, the states of a run, the check directly before each attempt, and the preview.

New: tables for schedules, runs, covered messages, and summaries; the request form; the instructions and the answer check for conversation text; the purpose of a spending row; and a queue that runs one summary at a time. The limits of `Ask mesh` on open runs and on runs in a thread do not fit a schedule, because one hourly summary makes 720 runs in 30 days. Mesh health summaries use the question path of milestone 6 without its thread limits.

These contracts change with milestone 6b, as its first task: the rule for missed schedule times and the process table in [runtime and operations](../../architecture/runtime-and-operations.md), the retention and audit lists in the [access model](../../architecture/access-model.md), the sentence about shared budgets in [Mesh analysis](mesh-analysis.md#saved-briefings-and-rule-drafts), and a row for summaries in the [API requirements](../../architecture/api-requirements.md). Milestone 6c adds the push signing key to the secrets, the push services to the external recipients, and a row for push devices.

## Decisions

The owner decided these points on December 25, 2026:

| Point | Decision |
| --- | --- |
| Channel text to the model provider | Yes, for each channel that an administrator turns on |
| Direct message text to the model provider | Yes, with a separate switch |
| Delivery | In BunnyUI with a notice, and phone push |
| HTTPS for phones | Tailscale Serve, inside the owner's tailnet only |
| Monthly limit | 5 USD for summaries |
| Placement | Directly after milestone 6, before cutover |

The proposed model is Claude Sonnet 5.6, the default of milestone 6. Claude Haiku 5.5 costs less, but the evaluation of milestone 6 removed it because it wrote false statements. The chosen model must also pass an evaluation with fictional messages. A real message goes to a provider only after the owner turns on sharing in BunnyUI.
