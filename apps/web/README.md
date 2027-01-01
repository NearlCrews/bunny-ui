# BunnyUI application interface

The application provides the unified map, topology, traffic, and node workspace over synthetic replay and configured Meshtastic and MeshCore observations, plus owner sign-in, watched metadata, scoped API credentials, sessions, access audit, source and trusted-plugin inventories, and the isolated `/catalog`. Sources supports MQTT and direct serial, Bluetooth, and TCP configuration. Direct transport health distinguishes a verified radio session from an open gateway connection and LoRa signal evidence. Physical-radio acceptance remains separate. The interface also covers manual diagnostics, automation rules, and the list of alerts. `Messages`, virtual nodes, and Tailscale names have their own [feature references](../../docs/design/features/). `Ask` answers questions at `/analysis`, and calculates facts without a model at `/analysis/facts`. See the [analysis guide](../../backend/ANALYSIS.md).

The workspace uses `/api/v1/workspace` for authoritative counts, filtering, time windows, positions, freshness, and provenance. See the [query contract](../../backend/WORKSPACE.md), [feature design](../../docs/design/features/unified-workspace.md), and [renderer contract](src/rendering/README.md).

## Development and delivery

Run the checked-in dependency installation from the repository root. The Vite
server at `http://127.0.0.1:4174` proxies API requests to a local backend on port
4180. Create a dedicated development fixture and start its app with the Vite
origin so that it accepts the browser's Host and Origin.

```sh
fixture_state=$(uv run --locked python deploy/fixture.py init)
uv run --locked python deploy/fixture.py --state "$fixture_state" up

uv run --locked python - "$fixture_state" <<'PY'
import subprocess
import sys
from pathlib import Path

from deploy.fixture import load, require_local_engine

require_local_engine()
stack = load(Path(sys.argv[1]))
with stack.operation_lock():
    stack.reject_pending_restore()
    subprocess.run(
        stack.command(
            "up", "--detach", "--no-deps", "--no-build", "--wait", "--wait-timeout", "90", "app"
        ),
        env={**stack.environment, "BUNNY_UI_PUBLIC_ORIGIN": "http://127.0.0.1:4174"},
        check=True,
        timeout=120,
    )
PY

npm run dev:web
```

Open `http://127.0.0.1:4174`. To return this fixture to the normal standalone
loopback address, run its usual `fixture.py up` command. The backend then serves
`dist` at `http://127.0.0.1:4180`. To rebuild the production browser files, run:

```sh
npm run build:web
```

`npm run preview:web` serves compiled static assets for isolated catalog checks; it does not supply a backend API. Visit `/catalog` directly to view the catalog without requesting authenticated data. Run the root formatter, lint, type, unit, build, boundary, and browser gates before treating changes as verified.

## Structure and contracts

- `shared` owns the supported HTTP boundary, generated contract aliases, formatting, pagination, and browser preferences for appearance, units, and the basemap.
- `live` owns one snapshot/event coordinator and browser transport lifecycle. Features never open their own streams.
- `ui` contains reusable native primitives and their accessible state behavior.
- `features` composes the primitives. `features/mesh` owns workspace queries, selection, filters, evidence, and local presentation state.
- `rendering` accepts a scene, emits selection callbacks, and owns graphics resources. It cannot call application APIs or import features. Map and topology adapters load independently.
- `App.svelte` composes authentication, the session, and the event stream. `Shell.svelte` composes the panel, the places, the pages, the map, and the drafts that outlive a page. `routes.ts` names every page, its address, and its place. `CatalogPage.svelte` composes the catalog from the examples that features supply.
- `styles/index.css` loads the bundled font, generated tokens and themes, base styles, utilities, shell, primitives, and features in cascade order. The MapLibre stylesheet loads with the map adapter.

The theme generator resolves semantic tokens into CSS before the build. The browser
selects the theme on `<html data-theme>` before the application mounts.
`Match this device` is the default and follows device changes while the page is open.
`Light` and `Dark` are saved in this browser and also apply to sign-in.

`Units` works in the same way. `Match this device` follows the region of the browser's
language, and `Miles and Fahrenheit` or `Kilometers and Celsius` is saved in this browser.
`shared/units.ts` converts stored metric values at the display, and `shared/unit-choice.ts`
holds the choice. A view reads `liveUnits()` and changes with it. Code that draws outside
Svelte uses `readUnits()` and `onUnitsChange()`. An answer in Ask and the facts beside it
stay in metric units. See [units](../../docs/design/system/foundations.md#units).

The map starts with `Streets and place names`, which requests the map from OpenFreeMap.
Settings, Appearance explains that the provider can see the area you view.
Choose `No map, only a grid` to keep the radio map without requesting tiles.
That choice is saved in this browser.

API models are imported from the generated `contracts/foundation-client` output. Browser requests use same-origin session cookies and the same `/api/v1` routes as external clients. Tokens never enter URLs or local storage, with one exception: the link of the installer carries the setup token after `#`, which a browser does not send. `AuthGate` removes it from the address at once. A successful credential request displays its token once in transient component memory; a replay without a token is explained. Leaving Access or explicit logout destroys that component and its issued-token state. Session expiry retains both behind the required sign-in form for the same owner. Mutation retries reuse an idempotency key only while the submitted body remains unchanged.

Map, All radios, Topology, Traffic, and Links share one workspace state (`features/mesh/mesh-state.svelte.ts`), and the map stays mounted on every page. Queries use one explicit UTC half-open window. Applying filters aborts obsolete reads; late callbacks cannot replace newer data. Pause freezes the displayed result and range while collection continues. Historical selection outside the result retains its original evidence window. The workspace labels fixture data and observation-only capabilities. Watch changes wait for a newer authoritative snapshot or workspace result in the same epoch to confirm the projector's state. After 12 seconds without confirmation, the control becomes available again, requests a snapshot refresh through the existing shared stream, and explains that confirmation was not observed. Confirmation and view disposal cancel the timer. Source names, node identities, and reporting/receiving endpoints remain separate. Missing signal stays distinct from zero. Access inventories use opaque cursor pagination; audit pagination retains one explicit 24-hour window.

Full-view observation statistics and the Traffic list also load only when their views open. Panel reloads refresh authoritative workspace data before resetting a render failure.

## Shared event lifecycle

The browser profile uses a named SharedWorker with one EventSource. A consistent snapshot establishes the initial cursor. Snapshot catalogs are bounded previews with exact totals and explicit truncation; partial source catalogs receive an incomplete-overview label. Filtered workspace reads and paginated source inventories remain available for the full collection. Domain changes coalesce background snapshot and workspace reads, waiting at least 3 seconds after completion and up to 30 seconds after slower reads. Explicit actions refresh immediately. An unchanged cursor skips a workspace read until its presented data is 30 seconds old, keeping freshness and moving windows current without repeating the query for status-only snapshots. `resync` closes the old source and resumes from a fresh cursor. Generation checks discard stale connections and late reads; stopping aborts an in-flight snapshot request and cancels retries.

Each tab renews a 180-second subscription lease. Sweeping an inactive lease unsubscribes without closing its port; a resumed heartbeat or refresh registers it again and requests a fresh snapshot. Explicit removal and port errors close it. The last subscription stops requests and timers. A port that missed a known sign-out cannot resume into a later session.

Server expiry and explicit logout notify every attached tab. Expiry keeps the view inert behind a required modal sign-in form, preserving drafts and a one-time Access token for reauthentication by the same owner. Explicit logout clears the identity, snapshot, and workspace context. A BroadcastChannel also carries sign-out to the per-tab fallback. Where SharedWorker is unavailable, HTTPS and loopback development may use one EventSource per tab; other plain-HTTP clients receive a manual-refresh explanation. HTTPS with HTTP/2 is recommended for that fallback.

## Browser reference

- Setup and sign-in: `Setup token`, `Username`, and `Password` labels; `Create owner account` and `Sign in` actions.
- Workspace: `[data-testid="foundation-workspace"]` exposes `data-stream-state` and the non-secret `data-snapshot-cursor`.
- Places: `nav[aria-label="Main"]` holds `Map`, `Messages`, `Ask`, and `Settings`. A page below a place shows one link back instead. Settings lists `Connections`, `Alerts`, `Phone app`, `Appearance`, and `Account`, and its section `Advanced: expert views, rules, and sharing` lists the rest. The permissions of the account govern which pages it can open.
- Map options: the section `Filters and time` at the end of Map and Topology. `Map legend` or `Graph legend` in the toolbar holds `All known connections`, and on the map `Radio lines` and `MQTT lines`. All radios, Traffic, and Links show the filters above the list.
- Radio selection: native row buttons with `aria-pressed`; `Watch` or `Stop watching` queues metadata work.
- Access: `New key` opens `/settings/access/new`. Its form has `Name of the program`, permission checkboxes, `Stops working at (UTC)`, and `Make key`. The new key then appears once in `#issued-token`, with `Copy` and `I saved this key`. `Remove` opens a native modal dialog.
- Catalog: `/catalog`, `Run local example`, `Reset example`, and `Open confirmation` are genuinely local interactions.

The catalog loads its 5,000-node rendering example only when requested. It uses production adapters, fictional coordinates, and no application API or tile requests. Browser checks exercise real WebGL frames, repeated disposal, scale, basemap failure, keyboard selection, responsive layouts, missing positions, query races, and pause.

Access, Storage and history, Trusted plugins, Sources, Rules, Messages, the pages of `Ask`, and the component catalog are separate tasks from the initial map workspace, so each loads when its route is opened. The direct-radio, MeshCore, storage, and rule catalog contributions also load on demand inside the isolated catalog. Neither the catalog nor its contributions make an application API request. Access checks for admin permission before it requests its module.

The [packet view](../../docs/design/features/packet-view.md) in `features/mesh/packets` loads when a person turns it on, opens `Latest packets`, or traces a route. `PacketFeed` reads the packets, `PacketLayer` draws them on a layer above the map through `MapOverlay` in `rendering/contracts.ts`, and `Trace` follows one request for a route. The canvas has the drawn paths in `data-paths`, so a test can compare them with the records.

The pages below a radio load when a person opens them: `Place on the map`, `Remote requests`, `Compare routes`, `Reported connections`, `Public key`, `Previous IDs`, and `Details`. The details of a line and of a packet do the same. `features/mesh/radio/tools.ts` holds their loaders, and `ui/LinkRow.svelte` draws the rows that lead to them. The page of a radio stays in the initial workspace, so its heading, focus target, and the link back do not wait for a part. Each part loads, fails, and tries again on its own, and it reads its data only after its module arrives. Drafts and open reviews belong to the workspace, so they survive `Back`. Refreshes of the workspace update an open page without discarding what was typed.

Every deferred route and panel uses `LazyFeature`, which supplies one announced loading state, `Try again` for a failed module download, and the render error boundary. Do not wrap it directly in another `FeatureBoundary`. Loaders are constants in `Shell.svelte`, `MeshPanel.svelte`, or `radio/tools.ts`, and `LazyFeature` calls them only when it mounts or when a person tries again. Snapshot and identity updates therefore do not reload the module or remount an active form. Session expiry keeps the loaded route mounted and inert, including a one-time Access token. Leaving a pending route prevents the late module from mounting or requesting settings. Navigation retains a usable focus target while content arrives.

Deferred routes and panels have these limits:

- The first visit or node selection needs the application server to deliver the module. Nothing is prefetched, so a disconnected browser shows `Try again` instead of the route or panel.
- `Try again` after a render error remounts the feature and discards its unsaved input and any displayed one-time token.
- The catalog has no application shell. Until its module arrives, the page shows only that it loads or `Try again`, without the catalog header or skip link.

Unit tests cover stream sharing, cursor recovery, expiry, logout, aborts, late callbacks, retry cleanup, request shape, idempotency keys, page deduplication, and missing-versus-zero display. Real-browser checks own layout, focus, cross-tab sharing, cookie behavior, and end-to-end setup and credential workflows. Passing unit checks alone does not establish those browser results.

## Regression budgets

`npm run budgets:web` checks the compiled shell's complete initial static dependency graph, individual renderer and worker budgets, and aggregate JavaScript size including deferred routes. The Vite production manifest and HTML preloads identify the initial JavaScript; a shared file remains part of the shell when it is statically imported. It runs after `build:web` in `verify`. The milestone 2 record defines query, payload, and browser frame thresholds separately. A changed budget requires measured evidence and documentation; splitting a file merely to evade a size guard is not an optimization.

## Storage and history

The M3d interface at `/settings/storage` loads from Settings for administrators and
observers. Observers read status and summaries; policy actions require `admin`, and exports
require both permissions.
It presents measured usage, unknown probes, the current pressure decision, revisioned
policy changes, UTC summaries, bucket completeness, and bounded metadata downloads.
Policy drafts survive background refresh and reauthentication. An uncertain save reuses
the same request key; a revision conflict keeps the draft until the current policy is
reloaded. Confirmation is reserved for a change that measured usage predicts will stop
detail collection. Summary tables distinguish missing, provisional, final, and lossy
buckets, and never add distinct counts across time buckets.

The isolated catalog includes pure fictional normal, restricted, stopped, unknown,
and summary-only states. See the [feature reference](../../docs/design/features/storage-and-history.md).
The M3d checkpoint records verification
and acceptance status; implementation alone does not establish milestone acceptance.

## Automation rules and attention

`/rules`, `/rules/{id}`, and `/rules/new` load when opened and require `rules:manage`.
`features/rules` owns the editor, the preview, and the run history. `features/attention`
owns the list of alerts, which every signed-in account can open. Neither imports the other.
Drafts live in `Shell.svelte` until they are saved, discarded, or cleared by a sign-out.
A `rules.changed` event refreshes the open rule without replacing unsaved edits. See the
[feature reference](../../docs/design/features/automation-rules.md) and the
[service guide](../../backend/RULES.md).

## Messages

`/messages` and `/messages/{id}` load when opened and require `messages:read`.
`features/messages` owns the list, the conversation, the composer, storage, and decoding.
`thread.ts` joins pages and groups tapbacks. Drafts live in `Shell.svelte` until they are
sent or cleared by a sign-out. A draft keeps the request key of an attempt whose result is
unknown, so a repeated attempt cannot send twice. The `messages.changed` event names
nothing, so the page reads again what it shows. See the
[feature reference](../../docs/design/features/messages.md) and the
[service guide](../../backend/MESSAGES.md).

The production build removes comments and indentation from the graph renderer's shader
text (`build/shader-text.ts`), because the bundler cannot shorten string literals.
