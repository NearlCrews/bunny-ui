# Manual diagnostic design reference

Status: accepted M4a design under owned synthetic verification. Captured and visually inspected December 24, 2026, from the compiled owned fixture. All identities, locations, accounts, and results shown are fictional.

- [Desktop sender selection](command-ready-1440.png): shared node inspector, explicit physical sender/channel, separate global transmission pause, and review before airtime use.
- [Compact observer history](command-observer-320.png): readable status/evidence without command authority, with unknown outcome and no automatic resend.
- [Desktop link review](link-review-1440.png): explicit membership and scope confirmation before combining histories.
- [Compact linked observer](linked-observer-320.png): combined history and original identities remain visible without editing authority.

The default workspace stays calm: identity trust, linking, and diagnostics are independent collapsed disclosures. Only a selected node loads these controls. They use existing buttons, field styles, native selects, confirmation dialogs, semantic tokens, and inspector behavior.

The form requires explicit radio and channel selection. A resumed global queue is distinct from a paused displayed view. Resuming application transmissions warns that other users' eligible queued requests may also send. Commands remain unavailable without permission, a verified physical source, an enabled channel, or required MQTT prerequisites.

Recorded history preserves the physical sender, target, source, request/change time, and evidence. Traceroutes display forward and reverse hops and separate signal arrays. Missing signal and missing replies remain unknown. Completion by correlation does not establish sender identity. Broker acceptance does not establish radio transmission or a reply.

Drafts and original uncertain bodies/idempotency keys survive a docked-to-sheet remount and reauthentication. Dismissing an uncertain confirmation exposes a resumable action and prevents starting a replacement request. Canceling an unsubmitted or certainly authentication-rejected review restores editing; a genuinely uncertain earlier write keeps its exact retry intent. Explicit sign-out clears retained UI, including tabs already showing reauthentication.

The final compiled application suite passed 158 cases as part of the complete foundation gate. The desktop and compact captures were refreshed from the final passing fixture and visually inspected. Earlier focused selections remain historical correction evidence. The references cover exact retries, certain authentication rejections, reauthentication, role changes, complete keys, unknown traceroute relays, missing return paths, focus recovery, compact reflow, enlarged text, and accessibility. No capture establishes hardware or production-broker acceptance.

See [the service guide](../../../backend/COMMANDS.md), [identity review captures](../2026-12-24-identity-review/README.md), linking checkpoint, and [design component contracts](../system/components.md) for behavior and extension rules.

The accepted M4a result records the final full verification. Shared `review-actions.ts` owns attempt and dismissal semantics: the first authentication rejection is certain, while a lost original followed by a denial remains uncertain.
