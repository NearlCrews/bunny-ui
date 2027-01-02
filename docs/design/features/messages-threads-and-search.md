# Message reply chains and local search

Status: implemented for Meshtastic messages. Extends [Messages](messages.md) using the shared design tokens and message contracts.

## Reply quotes and chains

- Every message that answers a stored parent shows one line above its text with the name and the start of that message, from the loaded parent or its server-supplied `reply_preview`. The line is a button.
- Pressing the quote jumps to the answered message in its original place, highlights it, and shows a `Return to reply` strip at the top of the conversation. If the parent is outside the loaded window, the same button loads the surrounding window without merging it into the newest page on subsequent live updates.
- When `answers_packet` is true and no stored parent exists (`reply_preview` is null), the quote renders as a distinct non-interactive dashed block stating that the original packet was not received by this server.
- Meshtastic carries one reply ID per message (`reply_to`), so reply chains are assembled from `reply_to` links of loaded messages with cycle protection.
- A message with answers has a button with their number, such as `2 replies`. It stands at the first message of the chain, or at the earliest loaded one. It shows only that exchange in chronological order, notes that chains are linked by single Meshtastic reply IDs (and limited to loaded messages when earlier or newer pages exist), and offers `Show all`. `Show all` and `Escape` lead back to the same button.

## Private local search

- Search opens from `Search` in the conversation list or `Search this conversation` in an open conversation.
- Every search request uses `POST /api/v1/messages/search` with the query, scope, sender, date bounds, and cursor in the JSON body. Search words, people, dates, and message IDs never enter URLs, browser history, web storage, document titles, or logs.
- Search filters include scope (`All conversations` or `In <conversation>`), `Person`, `Date` (`Any time`, `Today` starting at local midnight, `Last 7 days`), and `Conversation`. An unmatched typed person or conversation shows a field error and does not run an unfiltered search.
- Paging (`Load more matches`), match highlighting, and background refreshes always use the submitted search parameters rather than unsubmitted edits in the form.
- Background refreshes run through `CoalescedRefresh` with `LIVE_BACKGROUND_DELAY` only when `snapshot.messages_cursor` advances and results or the match bar are in use, never abort a visible search or page load, and keep all loaded pages intact.
- Matched words are highlighted with `<mark>` elements built from plain text segments without HTML interpolation, treating `%`, `_`, and `\` literally.
- The search runs on the stored text. A mention is stored as the ID of a radio, so a search for the name of a mentioned radio does not find it.
- Results page forward with `Load more matches` via `next_before` cursors and disclose channels that do not save message text along with the count of messages in scope that have no saved text.
- Search failures, including `503 search_timed_out`, show a plain explanation and `Try again`.
- Selecting a result opens its conversation around that message, marks it with `Selected match` (including for own outgoing messages), highlights matched words, and provides `Prev`, `Next`, `Jump to newest`, and `Back to results`.
- Withdrawing `messages:read` clears search state and results from memory immediately. When message text is deleted or expires, every copy in the page goes with it at once: the message, quotes of it, reply drafts that answer it, the conversation list, and search matches.
- Matches that were kept while another page was open stay hidden until the server confirms them. If that check fails, the page shows the failure and `Try again`, and keeps the search words and the selected match.
- Closing search during a request stops that request. The search runs again when it is next in use. Selecting `Next` or `Prev` several times quickly lands on the last selected match.
