# Identity and manual diagnostics

Status: accepted M4a interface under owned synthetic verification. The
[compiled reference](../2026-12-24-manual-commands/README.md) contains inspected
desktop and compact captures. The [service guide](../../../backend/COMMANDS.md)
documents the supported APIs and transmission evidence.

## Shared workspace

The page of a radio ends with `Advanced radio details`. Its rows open one page
for each task: `Remote requests` for manual diagnostics, `Public key` for trust,
and `Previous IDs` for explicit links. Each page has an address, one task, and a way back to the row
that opened it. The map, its filters, and the selection stay as they are. A page
loads its feature code when it opens. The controls use the shared fields, buttons,
native selects, and confirmation dialogs.

Every observed node remains visible regardless of control support. Read-only
users can inspect public trust evidence, current groups, command readiness, and
recorded diagnostic history. Administrative identity decisions require `admin`;
diagnostics and cancellation require `radio:command`. Changing global queue
pause requires both permissions. Missing permission and unsupported capability
have explicit explanations.

## Trust and explicit links

Key review shows the current public claim, its provenance, trust, conflict, and
revision. An unsigned claim cannot replace a trusted key or silently freeze an
authorized operation. Pinning reviews a public-key decision and never returns
or changes private identity material.

Linking searches bounded same-network, same-protocol candidates by name or
native identity. The operator explicitly chooses and reviews group membership.
A confirmed link or unlink reloads the relevant workspace queries. Linked
history shows its membership scope while retaining original identities,
observations, watches, source bindings, and freshness. Unlinking changes future
query expansion without rewriting observations or historical sends.

## Requests and evidence

The operator selects a supported diagnostic. With one verified physical sender,
the page names it. With two or more, the operator has to choose. The channel field
starts with the channel from the last request BunnyUI accepted in this browser
for that sending radio, when that channel is still available under the same name
and index. Otherwise the field starts with the lowest available index. A person
can choose a different channel for each request. A review names the sender and
channel before queue submission and explains airtime use. The view's pause
control remains separate from application transmission pause. Resuming the
global queue warns that every eligible queued request, including other users'
requests, may send.

Readiness and history are snapshots with an explicit reload. History names the
actual sender, target, source, timing, lifecycle, provenance, and authenticity.
Directional traceroute hops and signal arrays remain separate; missing signal
is unknown. Broker acceptance and local acknowledgments do not prove target
execution. Correlation does not authenticate a sender. `No reply` does not
prove that a mesh link failed. `May have been sent` explains why automatic resend
is unsafe. Cancellation is offered only before dispatch.

A finished request shows what the radio answered: its name, its battery level and
other measurements, the radios that it hears with their signals, or its route. A
position shows only that it came, because `Place on the map` has it.

When a neighbor reply arrives, the request page refreshes the map. The map draws
the reported links admitted by the current filters when both radios have known
positions. In the current browser session, the latest reply seen for each
reporting radio brings those links into view even when Radio lines are off.
The requested links use the traceroute fade window, from 12 to 24 hours after
the link observation. The reply lists the reported radios even when a link
cannot be drawn. The existing map toolbar, report link, and sending review
provide the controls. A stored reply and recorded link evidence provide the
direction and signal. A link retained from a passive report keeps its own
freshness window.
This follows the [map and evidence principles](../system/principles.md#6-a-map-that-explains-itself).

## Drafts, focus, and recovery

Drafts and pending decisions belong to the workspace, so that `Back` and a change
between a wide window and a phone preserve them. An uncertain submission
retains its original body and idempotency key through dismissal,
reauthentication, and retry. A resumable action prevents a replacement send
while the first outcome is unresolved. Canceling an unsubmitted review restores
editing and returns focus. Explicit sign-out clears retained state across tabs,
including a tab already waiting for reauthentication.

## Optional source controls

Direct-source advanced settings expose separate, disabled-by-default command
radio and firmware MQTT proxy opt-ins. An approved broker authority and
separate insecure-transport opt-in are explicit. Editing an enabled capability
requires administrator and radio-command permission, including disabling it.
Source forms retain these settings during unrelated edits.

The form explains that broker downlinks can rebroadcast unrelated traffic over
local LoRa. Health presents verified prerequisites, scoped channels, and finite
proxy state separately from transport duration and RF signal. Neither saving
settings nor broker acknowledgment proves a remote path. These controls do not
configure radio firmware or change channel keys.

## Verification contract

Keep compiled-browser cases for explicit selection and review, permission
differences, exact uncertain retries, reauthentication, viewport remount,
cancellation and focus recovery, global pause warnings, and linked-query
reloads. Check 320-pixel reflow, 200% text, keyboard access, and automated
accessibility alongside actual desktop and compact captures. Preserve the
approved initial-load and lazy-feature budgets when extending these controls.

The accepted M4a result records the final full verification. Shared `review-actions.ts` owns attempt and dismissal semantics: the first authentication rejection is certain, while a lost original followed by a denial remains uncertain.
