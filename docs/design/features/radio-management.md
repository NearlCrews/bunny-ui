# Radio management

A person looking at a radio needs to know which device it is, how BunnyUI knows about it, and which settings they can actually change. The fleet lives in **Settings → Advanced**. The selected radio's **Manage radio** link opens the same record. Its map selection and keyboard focus can be restored on return. The list, radio details, name editor, and receipt have ordinary URLs.

## Fleet

Use the existing panel, search field, advanced disclosure, link rows, fact rows, and pagination controls. Show 25 records at a time, preserving search and filters on Back. Distinguish an empty installation, no matches, unknown values, conflicting reports, and a failed or unauthorized read. Tell the reader when the fleet changed between pages. No new token or top-level destination is required. Each row uses the radio's protocol and mesh group. The timestamp for an observation belongs to its sender. A connected source alone cannot establish when a remote radio was last heard.

## Name editor

The protected name editor loads separately from the observer view. Getting a summary reads cached state. A separate button initiates a radio read. A named physical source, fresh target revision, and available capability are required. Use the existing confirmation dialog to show the old name, new name, source, and possible announcement. A result distinguishes a confirmed readback, a refusal, and an uncertain outcome. Opening a bookmarked receipt or returning after a network error queries only saved state. Keep pending requests recoverable by the original actor and request key.

## Acceptance

Keyboard and compact-layout cases cover focus on entry and return, search, filters, paging, permission loss, empty results, and receipt recovery. The fictional 5,000-radio case checks the first page and continues by cursor. Browser cases exercise a mismatching readback and cancellation before dispatch. A separate integration test sends an HTTP request through PostgreSQL and the normal direct collector to a fictional TCP radio and verifies the returned name. No physical radio profile is qualified by those tests.

See the [fleet user guide](../../user-guide/radio-management.md) for the screen and the [implementation and qualification plan](../../plans/node-management/implementation.md) for other settings and protocols.
