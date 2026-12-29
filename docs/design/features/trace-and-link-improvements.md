# Trace and link improvements

## 1. Explain each traceroute hop

Keep the forward and return summaries on the radio page. Add a collapsed section that names the receiving radio, shows its reported SNR and observation time, and distinguishes a missing reading, an unknown relay, and an MQTT hop. Use the evidence selected for that direction. Older results can omit provenance and still be readable. Keep ambiguous zero values unknown when an MQTT copy disagrees with the radio copy.

Verify negative values, missing readings, unnamed relays, differing forward and return evidence, and mixed radio and MQTT copies using fictional traces. Check that the line sample and the map agree in both themes.

## 2. Compare recent traces

Load completed traceroutes for the selected radio from command history when the comparison opens. Let the person select two retained replies and compare the directions, named hops, reported signals, sender, and observation time. Show missing return paths and missing positions explicitly. Reading and comparing history uses the existing observe permission.

Verify a changed relay, radio-to-MQTT return, a timeout, older replies with sparse evidence, and pagination. Confirm that comparing or replaying results sends no command.

## 3. Choose the radio and channel

Open traceroute choices from the existing action on the radio page. Show eligible senders and their channels from command capabilities. Prefer the last accepted channel for that sender and keep the setting compatible with Remote requests. Explain the selected path and send only when the person confirms. Recheck the sender, channel, and command epoch before submission and retain the idempotency key until the outcome is known.

Verify one and multiple senders, a renamed or disabled channel, stale capabilities, a paused map, sending permissions, and a lost submission response. Use the synthetic command fixture to inspect exactly what is sent.

## 4. Inspect the radios a node reported

Open a focused view of one radio's reported neighbors from the radio page and after a neighbor reply. Keep the reporter, direction, signal, and age visible. Draw only the links with positions and keep the other radios in the list. Use the normal map and workspace queries so the current scope and time window still apply.

Verify an outgoing and incoming report, a report for an unknown radio, a neighbor without a position, a reply with no neighbors, and links that appear while the page is open. Check that opening the view sends no new request.

## 5. Fade links by the age of their evidence

Use the timestamp and freshness threshold for the directional evidence that supplies the line. Keep it fully visible through half its freshness window and fade it to 72% at the threshold. Keep selected links, active traces, and forced colors at full strength. Use the historical cutoff for paused or historical views and update a live view once a minute.

Verify the threshold boundaries, unknown timestamps, a new report that brightens a link, both themes, three zoom levels, and a paused view. Check worst-case contrast against the casing and the JavaScript size budget.

## Delivery and verification

Implement hop evidence and its shared direction presentation first. Then build history comparison, the sending choices, and the focused neighbor view. Add fading using the existing workspace freshness thresholds. Keep new panels lazy so opening the map does not fetch history or load their code.

For each slice, reproduce the reported odd results with fictional data, test the normal entry point, and fix confirmed regressions before the next slice. Use Chromium at desktop and phone widths with keyboard focus, reduced motion, and both themes. Finish with contract checks, the web unit suite, the compiled browser flows, dependency boundaries, and the production build and size limits. Capture screenshots and update the map and requests guides.

## Verification on December 29, 2026

The local build passed 786 web unit tests, 61 compiled Chromium cases, and 33 PostgreSQL movement cases. The Chromium checks cover confirming the sender and channel, refusing a channel that changed, comparing saved replies, following a reported connection without a position, and restoring focus on Back or Escape. The opacity checks use the same style expression as the map and cover the fade boundaries, an unknown time, and selected links.

The build emits 218,428 bytes on initial load and 2,818,091 bytes in total. Loading the radio overview only when it opens brought the initial bundle under its existing limit. Type, lint, contract, theme, style, and dependency checks passed. Svelte reported two pre-existing warnings in the phone settings page.
