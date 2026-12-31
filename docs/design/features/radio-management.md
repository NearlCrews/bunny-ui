# Radio management

A person looking at a radio needs to know which device it is, how BunnyUI knows about it, and which settings they can actually change. The fleet lives in **Settings → Advanced: expert views, rules, and sharing**. The selected radio's **Manage radio** link opens the same record. Its map selection and keyboard focus can be restored on return. The list, radio details, access pages, setting editors, and receipt have ordinary URLs. A paused or historical map view opens the details without the access pages. They say so and link to the live details.

## Fleet

Use the existing panel, search field, advanced disclosure, link rows, fact rows, and pagination controls. Show 25 records at a time, preserving search and filters on Back. Distinguish an empty installation, no matches, unknown values, conflicting reports, and a failed or unauthorized read. Tell the reader when the fleet changed between pages. No new token or top-level destination is required. Each row uses the radio's protocol and mesh group. The timestamp for an observation belongs to its sender. A connected source alone cannot establish when a remote radio was last heard.

## Radio name access

Link to **Radio name access** from the selected radio's details. On that page, identify the radio, its connection, and the operation the owner is authorizing. Opening the page and changing access use stored information. Reading a name from the radio remains a separate action.

For an unqualified radio, explain what prevents enrollment. For an eligible radio, offer enrollment after review. Once enrolled, keep revocation available even if the radio disconnects. If the radio or its access changed while the panel was open, show the current state and let the owner decide again. A new enrollment requires a fresh name read before an edit.

## Name editor

The protected name editor loads separately from the observer view. Getting a summary reads cached state. A separate button initiates a radio read. A named physical source, fresh target revision, and available capability are required. Use the existing confirmation dialog to show the old name, new name, source, and possible announcement. A result distinguishes a confirmed readback, a refusal, and an uncertain outcome. Opening a bookmarked receipt or returning after a network error queries only saved state. Keep pending requests recoverable by the original actor and request key.

A MeshCore radio uses the same editor. Its hint gives the longer limit and says how much of the name fits in an announcement with a location. A repeater's name can be read, and the page says that BunnyUI cannot change it.

## Remote name

The remote name uses the name editor, with its own title, access page, and words. Before the owner allows it, the access page says that requests travel over the mesh, what the other radio must already permit, what a request can change there, and which public key replies must match. Name the connected radio that sends. Explain a radio that stays silent without guessing the reason: it can be out of reach, or it does not accept requests from the connected radio.

## Display timeout

The timeout uses the same access page, editor, confirmation, and receipt as the name, with its own words. Each setting needs its own permission, so an owner who allowed names has not allowed a change that restarts the radio. Its links appear only for a radio that BunnyUI has tested with this setting.

Offer a list of durations instead of a number field. Say what a zero means on the tested build, such as **Firmware default (10 minutes)**. Keep an unusual saved value in the list, so opening the page never suggests a change. The confirmation says that the radio restarts, and its button repeats that. While the radio restarts, the receipt says that the change is saved and that BunnyUI is waiting. It reports success only after a new connection has read the setting.

## Changes that can cut off access

The modem preset and a restart use the same pages, with a stricter confirmation. Say what stops working, and then how to get the radio back, in that order and above the button. The person types the last four characters of the radio's ID, which names the radio and not the change. Keep the button in the danger color and disabled until the text matches. Each review starts with an empty field. Offer a restart as a choice between **Keep running** and **Restart the radio**, so opening the page never suggests one. Report a restart as done only when the radio counted a new start.

## Acceptance

Keyboard and compact-layout cases cover focus on entry and return, search, filters, paging, permission loss, empty results, and receipt recovery. The fictional 5,000-radio case checks the first page and continues by cursor. Browser cases exercise a mismatching readback and cancellation before dispatch. A separate integration test sends an HTTP request through PostgreSQL and the normal direct collector to a fictional TCP radio and verifies the returned name. No physical radio profile is qualified by those tests.

See the [fleet user guide](../../user-guide/radio-management.md) for the screen and the [implementation and qualification plan](../../plans/node-management/implementation.md) for other settings and protocols.
