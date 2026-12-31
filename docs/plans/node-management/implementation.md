# Implementation and acceptance

This proposal adds native management to the [radio command contract](../../architecture/radio-commands.md). The [observation model](../../architecture/unified-observation-model.md) owns fleet facts, the [access model](../../architecture/access-model.md) owns actor permissions and secrets, and each connector owns its physical radio. The current [command implementation](../../../backend/COMMANDS.md) and [phone app settings grant](../../../backend/VIRTUAL_NODES.md#settings-changes) are compatibility constraints.

## Data and capability discovery

1. Build a paginated fleet projection keyed by BunnyUI node ID with protocol and network identity. Join direct source bindings, observed target firmware or model, last heard, and path provenance. A currently connected gateway does not imply a remote target is online. Track last contact, last successful management read, and source connection state separately. Preserve unknown values and timestamps. Reuse existing filters, paging, and visibility rules.
2. Maintain a versioned catalog per adapter. For each setting or action record the upstream symbol, firmware revision and role, target type, transport, minimum rights, required features, group or slot, unit and bounds, read and write support, possible side effects, verification method, and release disposition. Compile it from pinned schemas and reviewed command manifests. Explicitly classify legacy aliases, reserved values, read-only reports, and deliberate exclusions. Fail CI for new unclassified fields or commands. Only send the descriptors needed for the selected group to the browser.
3. Resolve effective capability on the server for the specific actor, source generation, target identity, firmware, transport, and operation. Distinguish “known to the firmware,” “path could work,” and “verified here.” Return a concise reason and next action when the owner is missing a prerequisite. A discovery or public-key record is evidence of identity only. Never start a remote login, contact import, channel change, or read while computing capabilities.
4. Store sanitized reads with their section, slot, target, responding source, age, and a revision for conflict checks. Scope caches to protocol, network, firmware, permissions, and identity binding. Store only necessary safe state and disclose secrets as configured, absent, or unknown where the protocol can establish that. Revoke transient grants and invalidate evidence on source reassignment, key change, restore, firmware change, or session loss as applicable. Discard stale edit drafts if bindings change.

## One API, one physical owner

Suggested API additions are scoped under the current version. Final shapes go through OpenAPI generation and compatibility checks before the UI uses them.

| Proposed operation | Contract |
| --- | --- |
| List fleet facts using the existing nodes API or a paginated fleet projection | `observe:read` returns the facts already visible to that actor. No probes. |
| Get a node's management capabilities and cached sections | `admin` for administration details. Report status, provenance, safe values, revision, and available paths. Never issue a live read from a GET. |
| POST a named read for one target and group | Require both `admin` and `radio:command` for live management. Bind the specific source, target, route, and epoch. Apply global controls. Return an operation ID. |
| Preview and apply typed field edits | Preview requires `admin`, validates stored facts without a probe, and returns a safe diff, recovery hints where needed, and the expected revision. Apply requires both `admin` and `radio:command`, a fresh revision, explicit path, and idempotency key. Changed input under a reused key conflicts. Each write has a finite deadline. |
| Read operation status or cancel a waiting operation | Reading a receipt requires `admin` and access to that target’s management history. Return safe results per group, including the original actor and source as allowed. Canceling a waiting operation requires both `admin` and `radio:command` plus access to the operation. Once a write was sent, a canceled wait cannot undo it. |

One candidate route family is `GET /api/v1/nodes/{id}/management` for capabilities and cached sections, with `POST` to its `reads`, `previews`, and `changes` subresources. Retrieve a receipt via `GET /api/v1/management/operations/{id}`. Reuse the existing HTTP error, origin, pagination, and idempotency conventions. A permission refusal, a revision conflict, and a radio that acknowledged a change but did not return a readback must remain distinguishable to API clients.

Keep the existing diagnostic request DTOs and their storage decoding functional for earlier clients and stored rows. Introduce a management operation family with typed payloads and a tagged protocol-specific destination in the same dispatch infrastructure. Meshtastic node numbers and channel slots and MeshCore public-key identities and paths cannot share an unqualified address field. Reject cross-network identities, ambiguous abbreviated addresses, virtual sources, and placeholder targets. The interface may suggest a source. A new radio, route, or transport always requires renewed review. Exclude management operations from the existing diagnostic and message list, detail, cancel, and event projections. Test a known management operation ID against every legacy endpoint with observer, diagnostic-only, and message-only credentials, including the own-message cancel path.

Extend the [command port](../../../backend/src/bunnyui/ports/commands.py), [routing policy](../../../backend/src/bunnyui/domain/command_routing.py), [persistent command model](../../../backend/src/bunnyui/storage/command_tables.py), and [dispatch service](../../../backend/src/bunnyui/runtime/command_dispatch.py). Add protocol-specific prepare, execute, correlate, and readback handling at the connector boundary. The [MeshCore source](../../../backend/src/bunnyui/runtime/meshcore_source.py) is an observation adapter today. Extend its owner loop deliberately, including how replies and unsolicited events share one connection. A source connection has one reader and one writer coordinator across diagnostics, messages, phone clients, and management. Reuse locking and codec logic from virtual-node settings where fidelity is proven. Preserve the existing per-endpoint grant and refusal rules.

## From an edit to a result

- **Read and review.** Read the precise group under the selected path. Show the proposed field changes, target, sending radio if remote, consequences, and any shared-airtime use. Declare the unit of application: a single property, a slot, a whole section, or a multi-step operation. Show the planned order if it matters. A settings page never writes its displayed defaults just because it opened.
- **Validate and prepare.** Check application and target authorization, source identity, firmware, fresh section revision, pause, rate limits, frame sizes, and impact before dispatch. Hold an exclusive setting/target lock and re-read if the protocol requires a whole section. Merge only edited fields. Preserve unknown fields, unrelated bits, slot order, and hidden values. When the adapter cannot preserve them or distinguish an absent value from an omitted secret, block that write. Firmware without compare-and-swap can still be changed by another physical client between read and apply. Keep the window short and verify afterwards.
- **Send.** Before the first frame, recheck the grant, input revision, source generation, deadline, and installation epoch. For multipart operations track each leg durably with its parent operation and distinguish a preflight failure from a partial change. Keep credentials and transient session challenges out of that record. Enforce air pacing and bounded concurrency with the existing command queue. Serialize whole-section edits by target and group even if two physical gateways could reach that target. Take dispatch and section locks in a consistent order. No automatic alternate gateway, bulk edit, or silent repeated write.
- **Verify.** Record delivery, radio acknowledgment, and fresh target readback separately. Set “Verified” only when the named target returns the intended effective value on an attributable read. A normalized or clamped value is shown with what was requested. For restarts use a new authenticated session and the same identity. For a write-only setting state exactly what was acknowledged and what could not be checked. A timed-out or interrupted dispatch is “Outcome unknown.” A later explicit read may resolve its current state without repeating the write.
- **Recover.** On partial completion show the applied, failed, and unverified pieces. Never promise atomicity or automatic reversal on a protocol without it. An undo is a new authorized, verified edit when the previous safe values and a working path exist. Retuning, changing network access, replacing administration credentials, or rebooting can cut the path. Show how to reach the same radio locally before enabling such an action. If there is no credible recovery for that operation, keep it outside native management.

## Privacy and restoration

Keep the real authentication boundary on the backend. Recheck actor scopes, target visibility, and current path authority before execution. At receipt retrieval recheck the caller’s application permissions and show the target-side authorization evidence recorded at execution. Reading a receipt must work while the radio is offline and must never send a probe. Ordinary observers, diagnostic tokens, rule templates, phone sessions, plugins, and Ask do not inherit native management authority. An MQTT broker accepting a packet, a Tailscale device identity, or a transport connection is insufficient evidence of target authorization.

Use the existing secret-write mechanism for supported credential replacement. Restrict decryption to the process that sends the value. Present channel keys, Wi-Fi credentials, tokens, and administration passwords as write-only. Never offer extraction of a device's private identity key. Treat target session secrets as transient and scope them to the owner and session. Bound credential retention, discard pending values after terminal state or expiry, and apply the [restore policy](../../architecture/runtime-and-operations.md) so restoring a database cannot replay work or restore a live grant. A database backup recovers BunnyUI data. It cannot restore settings on the physical radio.

Audit who requested the operation, stable application target and source IDs, time, affected field names, and safe result. Exclude raw frames, values designated private, key material, login text, precise locations, and contact contents from general audit, logs, exports, event streams, previews, URLs, and model context. Restrict access to legitimately required live detail with the same field policy as cached detail. Test each output surface and database role, including backups and redacted error responses.

## Implementation slices and exit checks

| Slice | Required evidence before going further |
| --- | --- |
| Inventory and budget stub | Compare pinned protocol fields, commands, and build switches with explicit dispositions. Build the production baseline and representative fleet, group editor, and review screens. Measure initial raw/gzip, lazy feature footprint, and total emitted JS using the [existing guard](../../../scripts/check_web_budgets.mjs). Keep data-heavy catalogs on the server. If packing and reuse are insufficient, present measured alternatives before changing a limit. |
| Passive fleet | Seed fictional nodes seen through multiple sources, stale firmware, duplicates across networks, and unknown roles. Page and filter a large fleet. Deep-link and use Back on a phone. Assert zero commands, logins, and transmissions from all browsing paths. |
| First local edit | Migrate an existing database. Verify old commands still decode and API clients still work. On a fictional direct Meshtastic source run name read, diff, write, and independent readback. Test pause after preview, rejected scope, stale reads, changed physical identity, duplicate submissions, disconnection, and reboot between write and read. |
| Local setting families | Contract-test every admitted field, unit, enum, sentinel, slot, maximum frame size, and version/build gate. Compare before/after untouched fields including unknown or sensitive ones. Repeat for companion binary and each console role individually. Record expected clamps and absent readback. |
| Remote paths | Use two distinct authorized fictional identities plus an unauthorized target. Exercise refusal, bad trust, ambiguous route, stale session, reply from a different node, echoed submission, missing return path, shared queue, rate limit, timeout, and pause during a multipart edit. Preserve unrelated inbox and telemetry events. |
| High-impact operations | Check typed confirmation, recovery instructions, owner exclusivity, partial completion, failed rejoin, secret rotation, and backup/restore with pending work. Recovery may end in “connect locally.” An unverified path stays unavailable. |
| Product and release | Run applicable [contributor checks](../../../CONTRIBUTING.md), generated API/client and database privilege checks, protocol fixtures, browser and accessibility tests, and JS budgets. Check supported themes, keyboard and touch, reduced motion, 320 px and desktop, and scope-limited tokens. Update user guide, operator recovery docs, and compatibility table as each capability ships. |

Use deterministic fictional fixtures as the normal gate. Before advertising hardware support, run an expressly authorized, isolated acceptance case for the exact firmware, role, transport, and operation class. Record sanitized firmware and adapter revisions, method, requested value, observed result, restoration if applicable, and untested combinations. Start with a passive observation and a deliberate read, then a reversible write. Keep source-proven, fixture-tested, hardware-verified, and unavailable capabilities separate in the compatibility record.

## Implementation record

The first increment adds passive fleet routes, source and sender attribution, and protected name reads and changes in the existing command queue. The [feature record](../../design/features/radio-management.md) describes the screens. Database migrations 29 and 30 preserve existing observations and commands. HTTP access to management receipts is actor-bound. Each wire write is fenced by source generation, installation epoch, admission, and the global pause. A stale revision stops the setter. After an uncertain transmission the collector never replays the write on reconnect.

The Meshtastic schema and MeshCore companion opcode inventory have executable drift checks. A fictional TCP radio exercised a read, an offline preview, one write, and a separate verification read through the HTTP API, PostgreSQL, and the registered source provider. A second integration case interrupts the connection immediately after the setter and checks that a replacement collector reports the stored outcome without replaying the write. The [pinned firmware simulator](../../../experiments/firmware-simulator/README.md#verify-a-local-radio-name-change) independently verified a rename and restoration of the complete baseline record. The firmware can normalize the owner ID as part of the setter. BunnyUI reads a legacy owner when its public key matches the connected radio's handshake and keeps renaming unavailable if the setter would change its stored ID. [Pinned firmware implementation](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/modules/AdminModule.cpp#L759-L815)

The [table of tested radios](#tested-radios) lists what passed on hardware. A name change on a MeshCore companion, a MeshCore name over the mesh, and every other board, build, role, and connection type still require the corresponding qualification in the table above.

The v0.1.3 baseline was 223,995 bytes initially and 2,829,713 bytes in total. The new aggregate allowance is 2,845,000 bytes. The initial limits remain 224,000 bytes raw and 80,000 gzip. Both new lazy views are checked against the existing 50,000 raw and 16,000 gzip limits. Only the bundled map worker receives an additional minification pass. The reviewed production build measured 223,524 bytes initially (77,087 gzip) and 2,840,626 bytes in total. The fleet added 15,464 bytes (6,914 gzip) beyond the initial graph and the name editor added 18,891 bytes (7,568 gzip). Those lazy graphs share code, so their sizes cannot be added to calculate the total.

The isolated verification run passed 808 web unit tests and 3,345 backend unit tests. Of 2,120 integration cases, 2,118 passed on the first run. The error-detail and private-message route checks passed on rerun after correcting how management refusals are raised and adding the new routes to the privacy fixture. The remaining checks passed separately, including API contracts, production builds, 570 compiled-app browser cases, three compatibility browser cases, one MQTT browser case, Docker backup and restore, and dependency audits. Physical hardware acceptance is pending.

### Local name enrollment in v0.1.5

Opening **Radio name access** reads the saved state. Enrollment binds the name operation to one qualified radio, source configuration, transport, board, firmware, and role. The role comes from the local device configuration. A cached peer record cannot establish it. Enrolling or revoking access sends no radio command.

Revocation works from a bookmarked access page while the source is offline. A queued edit is rejected. If a write may already have been sent, its receipt records an unknown outcome. Re-enrolling requires a new read, including when the owner record itself has not changed. A restored installation also requires new enrollment.

The contributor checks passed 3,350 backend unit cases and 814 web unit cases. The production bundle measured 223,455 initial JavaScript bytes (77,159 gzip) and 2,844,495 in total. The Docker installation passed setup, backup, restore, and owner recovery. The isolated PostgreSQL and adapter checks passed 445 cases. The compiled fleet and name suites passed 25 browser cases, including keyboard approval, stale consent on a changed connection, and offline revocation at 320 pixels. The loopback firmware simulator supplied the expected board, role, and build, accepted a temporary name, and restored the complete original owner record.

### Sharing the connection

A name read or change can use a source that also serves phone apps or MQTT. All of them write through the collector, one at a time. While an app has an open batch of edits, the collector starts no name operation, because firmware saves nothing until the batch ends. After a change it reads the radio's settings again, so apps see the new name. An integration case covers an open batch, a rename beside a connected app, and the name that the app sees next.

### Display timeout

The display timeout is the second local setting. It shares the name's exchange, queue, receipts, and screens. Migration 32 gives each setting its own enrollment, so name access does not extend to the display.

The setting is `config.display.screen_on_secs`. The pinned firmware compares the new section with the saved one. If the timeout differs, it saves the section and restarts about seven seconds later. A zero keeps the display on for the firmware default, which is 600 seconds for a client and one second for a router. An e-ink display with a zero never turns off. Values above 2,147,483 seconds, about 24 days, are shortened to that limit, including the value that the phone apps call “always on”.

A change therefore ends in two connections. The first one reads the complete section, compares its revision, changes only the timeout, and sends the section. When the radio accepts it, the receipt becomes `restarting` and keeps a digest of the section that the radio should report. A later connection, at least ten seconds after the acceptance, reads the section and compares the digest. A match is verified. A difference is rejected as a mismatch, and the receipt shows the value that the radio reported. After three minutes without a reading, the outcome is unknown. A lost check can be repeated. The write never is.

Metadata does not report whether a radio has a display. Support therefore comes only from the tested list, the `display` part of `TESTED_RADIOS`, which also records what a zero means on that build. One [tested combination](#tested-radios) offers the setting.

The [firmware simulator](../../../experiments/firmware-simulator/README.md#verify-a-display-timeout-change) refused a stale edit, restarted 7.2 seconds after each change, kept the value, and restored the complete original section. Tests with fictional radios cover limits, special values, untested radios, stale readings, unknown fields, a lost check, a mismatch, and a radio that never returns. A Heltec V4 then passed the [hardware check](#tested-radios).

### MeshCore names

A MeshCore name uses the same routes, queue, receipts, and pages. Migration 32 accepts MeshCore radio IDs for enrollment. The radio reports its board as text, so a tested combination names the board, the complete firmware build, and the role in words.

A **companion** reports its name together with its full public key. BunnyUI asks for both, compares the name with the one that the owner reviewed, sends the new name, and waits for the radio to accept it. It then asks again. Only a second report from the same key with the same name counts as verified. The firmware keeps 31 bytes and would cut a longer name without saying so, so BunnyUI refuses one. An announcement that carries a location has room for 23 bytes.

The protocol gives no number to a request or its reply. BunnyUI therefore starts only while no other request waits for an answer, and it holds its own probes until the exchange ends. Packets that arrive in between are collected as usual. If the connection drops after the name was sent, the outcome is unknown, and nothing sends it again.

A **repeater** is read through its console, after `get public.key` returned the expected key. The value stays read-only, because a console can be shared through a gateway and its replies name no sender. A **room server** has no connection type in BunnyUI, so its name is unavailable.

To know the board of a repeater, the startup and each probe now also ask `board`. This command reads one fixed text. One repeater has passed the [hardware check](#tested-radios). No companion has, so their names stay read-only. Fictional TCP radios cover a read, a change, a radio that drops the connection after the write, another key, a refusal, and a repeater that can only be read.

### Remote names

An owner can read the name of a radio that has no connection of its own. The request goes through one connected radio, the sender. This is a separate setting, `remote`, with its own enrollment. Migration 32 covers it too. Permission names the target, its public key, the sender, and the sender's connection. If one of them changes, the owner has to review the access again.

BunnyUI offers a remote name only when exactly one tested sender is connected in the target's network, and the target's public key is known without a conflict. A radio known only through MQTT gets no offer. A radio that has its own connection uses that one. Each request counts against the pause between the sender's transmissions, and the deadline is 150 seconds. Messages and other requests can leave while BunnyUI waits for an answer.

**Meshtastic.** The sender encrypts each request for the target's public key, and it refuses if it knows another key for that radio. The target answers only if its owner listed the sender's key as an administrator. BunnyUI never adds that key. A read asks for the target's board, firmware, and role first. The name of an untested combination can be read and not changed. A change reads the owner record again, compares its revision, and sends the new record with the session key from that answer. Then:

- Only a reply that the target's key proves can supply a name. An acknowledgment proves nothing about its sender, so it can end an exchange and never confirms a change.
- The sender also reports that it transmitted. That report is not an answer from the target.
- A reply that arrived through MQTT ends the exchange. Delivery with the help of MQTT is a separate path, and BunnyUI does not manage radios over it.
- The change itself is sent once. If the check stays without an answer, only the read repeats, up to three times. Without an answer the outcome is unknown.

Meshtastic firmware [restarts about seven seconds after a name change](https://github.com/meshtastic/firmware/blob/65961e2cd524f1746e855357c1991a9d3f639892/src/modules/AdminModule.cpp#L854-L858), locally and remotely. The confirmation says so. The restart is the usual reason for a check without an answer.

**MeshCore.** A connected companion signs in to a repeater without a password, and asks for the repeater's public information. The sign-in works if the repeater already knows the companion, or if it accepts guests without a password. BunnyUI has no field for a password. The sign-in reply carries the start of the repeater's key, but the companion matches the information reply only by a number that it chose itself. The value is therefore read-only. A change would need the repeater's console, whose replies arrive as private messages, and BunnyUI has no owner for that inbox yet. A refused sign-in gets no reply, so it looks like a radio out of reach. Remote companions and room servers have no reading.

The [firmware simulator](../../../experiments/firmware-simulator/README.md#verify-a-remote-name-change) ran two simulated Meshtastic radios that hear each other. The target refused the sender until its key was listed. After that, the run read the name, changed it, refused a stale edit, waited for each restart, and restored the original owner record. Tests with fictional radios cover a reply from another radio, a changed key, a missing permission, a reply through MQTT, a lost reply, and a radio that gained its own connection. Two Heltec V4 radios then passed the [hardware check](#tested-radios).

### Settings that can cut off access

Two settings of a connected Meshtastic radio can take it off its mesh or stop it: the modem preset, and a restart. Each one has its own enrollment and its own part in the list of tested radios. One [tested combination](#tested-radios) offers both.

Both need more than a click. The access page and the confirmation say what stops working and how to get the radio back. The person then types the last four characters of the radio's ID. The server checks that text and refuses the change without it, so a script cannot send one by accident.

**Modem preset.** The setting is `config.lora.modem_preset`. BunnyUI offers Long Moderate, Long Fast, Medium Slow, Medium Fast, Short Slow, and Short Fast. It offers no turbo preset, because some regions do not allow one, and neither of the two deprecated ones. A radio with any other preset, or with its own bandwidth and spreading factor, can only be read. BunnyUI could not bring such a radio back to its mesh. The firmware also changes the region together with a preset that belongs to one region. The firmware applies a new preset at once and without a restart. BunnyUI reads the complete LoRa section, compares its revision, changes one field, and reads the section again on the same connection. Any other difference, such as a corrected region, is a mismatch. If the connection drops after the write, the outcome is unknown, and a new read shows the preset that the radio kept.

**Restart.** The value is the number of starts that the radio counted. The radio reports it when a connection opens. A restart asks for the next number, and the receipt stays `restarting` until a later connection to the same radio reports at least that number. A connection that returns with the old number proves no restart, and the request is rejected. Some boards keep their USB connection open while they restart, and then stay silent. BunnyUI therefore asks the radio for its state again 15 seconds after the first check, notices the new start, and connects again. If another radio answers on the port, nothing settles, and the outcome is unknown after three minutes. Some builds do not count starts, including the simulated one. BunnyUI can then only show that, because it could not confirm the result.

| If this happens | How the owner gets the radio back |
| --- | --- |
| The radio has another preset than its mesh | The USB, network, or Bluetooth connection does not use the radio path and keeps working. Choose the earlier preset in BunnyUI or in the phone app. |
| The radio does not return after a restart | Disconnect its power and its cable, wait a few seconds, and connect them again. Check the port of the connection in BunnyUI's settings if the radio got a new one. |
| The outcome of a change is unknown | Read the setting again when the connection returns. BunnyUI never repeats the change. |

These operations still need the phone app, the web client, or the firmware's own tool:

- The region, the frequency, custom bandwidth and spreading factor, transmit power, and channels with their keys.
- Wi-Fi, Ethernet, and Bluetooth settings, because they can end the connection that BunnyUI uses.
- Administrator keys, the identity key, Wi-Fi and MQTT passwords, and MeshCore passwords.
- The role, managed mode, and a shutdown.
- A factory reset, a reset of the node database, and firmware updates.
- Every MeshCore setting except the name.

The [firmware simulator](../../../experiments/firmware-simulator/README.md#verify-settings-that-can-cut-off-access) changed the preset, refused a stale edit, restored the complete LoRa section without a restart, and accepted a restart. Tests with fictional radios cover a missing confirmation, an interrupted write, a corrected region, a restart that did not happen, a board that starts twice, and another radio on the same port.

### Words and choices from the server

Each setting's labels, limits, choices, and explanations live in the [server's forms](../../../backend/src/bunnyui/domain/setting_forms.py). One set of routes and one page serve every setting. The browser keeps only a title and an address for each one, so another setting costs a few bytes of JavaScript. This matters because the production bundle has little room left under its size limit.

### Tested radios

BunnyUI ships a list of tested combinations in `TESTED_RADIOS`, with a part for each setting. A combination is a connection type, board, firmware build, and role. It names no radio or installation, so it applies to every owner. Each owner still enrolls their own radio, and that enrollment stays bound to one source, network, radio ID, and port.

| Board | Firmware | Role | Connection | Operation | Result |
| --- | --- | --- | --- | --- | --- |
| Heltec V4 | 2.8.4.069a8b4 | Client | USB | Read and change the long name | Passed on 2026-12-30 |
| Heltec V4 | 2.8.4.069a8b4 | Client | USB | Read and change the display timeout | Passed on 2026-12-31 |
| Heltec V4 | 2.8.4.069a8b4 | Client | USB | Read and change the modem preset | Passed on 2026-12-31 |
| Heltec V4 | 2.8.4.069a8b4 | Client | USB | Restart | Passed on 2026-12-31 |
| Heltec V4, through a Heltec V4 on USB | 2.8.4.069a8b4 on both | Client | Mesh | Read and change the long name | Passed on 2026-12-31 |
| RAK 3401 | MeshCore v1.19.0-a292187 | Repeater | USB | Read the name | Passed on 2026-12-31 |

The [hardware checks](../../../experiments/hardware-qualification/README.md) used the HTTP API, PostgreSQL, and the production collector. The name check read the name, previewed and applied a temporary one, confirmed it on the radio, and restored the original over a second connection. The owner record and all 36 configuration, module, and channel sections matched the private baseline afterward. The USB connection stayed open for 20 seconds after each change, although this firmware also restarts after one.

The other Meshtastic checks compared the same record and sections, and found no difference:

- **Display timeout:** 600 seconds to 45, and back. BunnyUI noticed each restart after about 19 seconds and confirmed each value within 28.
- **Modem preset:** Long Fast to Medium Fast, and back. The radio confirmed each change after about 2 seconds, and its counted starts did not change.
- **Restart:** BunnyUI confirmed the new start after 29 seconds.

The repeater check read the name through its console, compared it with a direct reading, and confirmed that BunnyUI refuses to change it.

The check over the mesh used two radios on USB. The target took the sender's preset and frequency slot, and its MQTT was off for the run, because both radios shared a broker. It read the name in about 6 seconds and confirmed the temporary name after 18 seconds and the original after 36. The target's own USB connection also reported the temporary name. Afterward, both radios matched their baselines.

Still untested on hardware are MeshCore companions, radios with an older owner ID, other boards and builds, TCP, and Bluetooth.

The check exposed a defect in container installations. The collector opened a USB port by its mapped path, while the enrollment named the saved path, so a queued read could never start. Both now use the saved path, and an integration case covers a mapped port.

The later checks on one radio exposed two more. A radio with a preset that BunnyUI does not offer, such as Long Turbo, could be changed and not set back. BunnyUI now only reads such a preset. A restart also stayed unnoticed for up to a minute, because the USB connection of the Heltec V4 stays open. The second probe described under [settings that can cut off access](#settings-that-can-cut-off-access) finds it sooner.

The check over the mesh exposed one more. BunnyUI reads the state of a connected radio about once a minute. A change that was queued at that moment was rejected, although the connection was fine. It now waits. A change on a remote radio also no longer starts such a reading.
