# Unified observation workspace

Status: implemented. The [delivery plan](../../plans/2026-12-23-architecture-and-delivery.md) owns milestone scope. The [design principles](../system/principles.md) and the [component contracts](../system/components.md#shell-and-navigation) decide the layout, and the record of the new layout names the place of each function.

The task is to see the combined observed mesh immediately, narrow it without losing context, and inspect the evidence behind a node, link, or traffic count. Map is the landing place. All radios, Topology, Traffic, and Links share its selection, filters, and presented UTC time range.

## The map and the panel

The map fills the window and stays mounted on every page, so a change of place keeps its position, zoom, and data. Topology draws its graph on the same area, beside the panel. The panel reports the part of the map that it covers, and the map frames radios in the clear part. The picture does not move when the panel changes its width.

A selected radio, link, or packet replaces the list in the panel. `Back`, `Escape`, and the Back button of the browser return to the list, to its scroll position, and to the row that opened it. When an address opened the object, focus goes to the heading of the list. A press on a radio or a line of the map opens it from every page, and the Back button of the browser returns to that page. A message, a question, and an open rule are kept. Where typed text or a new key would be lost, BunnyUI asks first. On a phone, a tap on open map space collapses the sheet and keeps its selection and drafts. Selecting a radio opens its sheet and centers the marker in the exposed part of the map. In the wider layout, a primary press on open map space clears a selected radio or link. The map choices are available by right-click or Enter, and a primary press can still set a draft location when the radio's place page is open.

Collection health comes from the server snapshot, and the state of live updates from the browser stream. One line at the top of the panel names a problem of either one and offers one action. Without a problem, the line is absent, except for replay data, which it always names.

## URL context persistence

Non-secret workspace filters (`search`, `protocol`, `network`, `source`, `connection`, `evidence`, `watched`, `node`, and paired UTC `since`/`until`), object selection (`selected_kind` and `selected`), and active view path synchronize with the browser URL for deep links and Back/Forward navigation. Visiting another place and returning restores the workspace context. Parsing validates all fields strictly, ignores unknown, duplicate, or invalid parameters safely, strips non-allowlisted or secret-looking query keys, and never resets filters or drafts during live stream refreshes.

## Query, evidence, and renderer semantics

The supported observation query API requires `observe:read`. The browser consumes its typed response, including authoritative packet counts, reception counts, signal sample counts, interval buckets, coverage, freshness, and provenance. It does not derive logical packet identity or infer radio links. Source, network, protocol, connection, evidence, watched, search, node, and explicit UTC time bounds have shared semantics. A source filter counts each matching logical packet once and only its matching receptions. Time ranges use an inclusive start and exclusive end.

Replay fixtures have an explicit reference clock and fictional positions. Cached, retained, imported, and possible-replay records remain inspectable without inflating traffic counters or becoming transmission triggers. Missing coordinates stay missing. A link has distinct transmitter, receiver, reporter, source, evidence type, timestamp, and optional signal. A missing reverse direction is never invented. Coverage describes only the supplied observations.

Counted reception totals and times exclude retained or cache copies, while the page of an object preserves those observation records separately. Aggregate link identity survives time-window changes. Position freshness is independent of recently heard traffic. Radios with the same position are drawn beside each other, so each one and the lines between them can be selected. Their reported coordinates stay as they are everywhere else. Topology lays out connected components, with the own radio and the selected one. A sentence in the panel counts the other radios, and the list holds them. A graph without a line is a statement with one action, and it tells a mesh without a known link from filters that can hide links. Compact link evidence uses stacked cards. Traffic charts label count and UTC axes, interval duration, zero values, and source gaps, with an exact table alongside them.

Shared tokens, native fields and buttons, node identity, notices, and table regions provide the controls and structured alternatives. A renderer adapter receives only a scene and selection callback. It never fetches application data or owns domain calculations. MapLibre and Sigma lifecycle resources are owned by the surface and disposed when replaced. Topology is loaded only when requested. Every canvas has an equivalent node and link list. The online basemap is on by default and takes its colors from the active theme. The viewer can choose `No map, only a grid` in Appearance, and the browser keeps that choice. Failed basemaps preserve positions, and renderer failure preserves the structured view.

One answer holds at most 5,000 radios and 10,000 links. In a larger mesh, `Find a radio`, `All radios`, and the links and traffic of one radio ask the server, so they are complete. The statistics name the three radios that sent the most, counted by the server.

Filtering requests a new bounded, consistent result. Refresh preserves the last usable result with a visible pending or failure message. Late responses cannot overwrite newer filters. Pausing freezes the presented dataset and range while collection and the shared event stream continue. Historical queries fix both endpoints. Clearing filters is explicit. Selection outside the current result remains identified with a reveal or clear action.

## Session retention and error isolation

When an authenticated session expires, the application keeps the current view, including administrator Access screens and any displayed one-time API token or form drafts, mounted inside an inert background while requiring sign-in in a modal dialog. The required re-authentication dialog prevents dismissal while expired and closes cleanly without a sign-in loop once authentication succeeds. Explicit sign-out clears the active identity and unmounts all authenticated views.

Core routes, lazy features, and workspace slots (map, list, and selected object) are wrapped in isolated Svelte 5 error boundaries (`<svelte:boundary>`). Render errors are attributed to their feature slot identifier and offer `Try again` without crashing the places, `Back`, or unrelated regions.

## Verification

Acceptance covers synthetic duplicate receptions across sources, missing positions, cross-protocol isolation, directional evidence, unknown and zero signal, stale records, excluded cache/backlog records, source gaps, filter and time boundaries, interrupted queries, pause, geometry of the map, panel, and sheet, focus after opening and closing an object, URL round-tripping and sanitization, session expiry retention, error boundary isolation, responsive 320/390/768/1440 px and 200% text layouts, reduced motion, keyboard navigation, and WebGL failure. The scale fixture contains 5,000 nodes and 10,000 directed links, including 1,000 nodes at 50 shared coordinates. Future command, messaging, retention, and analysis states keep their planned milestones.
