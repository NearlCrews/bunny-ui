# Design reference verification

Checked December 23, 2026, and extended December 26, 2026. This records checks of the specification. The record of milestone 6a has the checks of the running application.

## Check of the principles and the chosen design

- The [source list](sources.md) has 79 sources and 120 quotations. A script compared each quotation with the text of the downloaded page on December 26, 2026, and found all of them.
- The [chosen design](../2026-12-26-simple-first/index.html) was checked on 15 screens in windows of 1280 by 800, 844 by 390, 390 by 780, and 320 by 640 pixels. Automated checks for WCAG 2.2 levels A and AA found no violation. No screen scrolls sideways, has more than one main action, a placeholder, or a nested disclosure. Each control is at least 44 by 44 pixels, and the fields of a form share one edge and one height.
- The chosen design does not draw everything that the principles ask for: the connection notice, the handle and the full height of the sheet, `Center here`, an empty mesh, and the expert views except traffic. Mockups 26 to 28 and the record of the expert views cover the last of these.
- Automated checks do not cover text over the map picture, reading order, or whether people understand the design. The application was walked through with one screen reader on December 27, 2026. The test with people is recorded in the close of the milestone.
- The word and control limits, the edges and heights of fields, example text inside fields, and nesting are automatic checks of the application. `tests/foundation/page-checks.ts` holds them, and `themes.spec.ts` runs them on every screen.

### Contrast on the new map

| Pair | Foreground / background | Measured ratio | Minimum |
| --- | --- | --- | --- |
| Radio marker on land | `#72b6a8` / `#1c2426` | 6.75:1 | 3:1 |
| Radio marker on water | `#72b6a8` / `#33434a` | 4.39:1 | 3:1 |
| Attention marker on water | `#edb954` / `#33434a` | 5.71:1 | 3:1 |
| Own radio on water | `#ffffff` / `#33434a` | 10.28:1 | 3:1 |
| Line on land | `#95cdbf` / `#1c2426` | 8.85:1 | 3:1 |
| Line on water | `#95cdbf` / `#33434a` | 5.76:1 | 3:1 |
| Marker name on its plate | `#e7ece9` / `#121719` | 15.12:1 | 4.5:1 |
| Selected name on jade | `#0e1315` / `#72b6a8` | 7.99:1 | 4.5:1 |
| Cluster count, and sent message, on their fill | `#e7ece9` / `#18322d` | 11.46:1 | 4.5:1 |
| Place name on land | `#a3b1ae` / `#1c2426` | 7.11:1 | 4.5:1 |
| Water name on water | `#9fb6bd` / `#33434a` | 4.85:1 | 4.5:1 |
| Attention text on the panel | `#edb954` / `#1b2122` | 9.06:1 | 4.5:1 |
| Switch, turned off, on the panel | `#6f7e7a` / `#1b2122` | 3.84:1 | 3:1 |

Two pairs are too close to rely on: an attention marker beside a radio marker has 1.30:1, so it also carries an exclamation mark, and water against land has 1.54:1, so a place is never described by the color of the map alone.

## Declared contrast pairs

The [page of measured contrast](contrast.md) is generated from the theme files with linearized relative luminance and the WCAG contrast formula. It lists the lowest value of each pair in each theme. The generator refuses a theme with a pair below its minimum, and a check in the lint step refuses files that differ from their sources. Text pairs use 4.5:1. Meaningful boundaries, marks, and lines use 3:1.

These pairs fail in the dark theme, so the component contracts add a gap, a bar, or a pattern. The light theme uses the same treatment:

| Pair | Measured ratio | Required treatment |
| --- | --- | --- |
| Selection ring directly on a Meshtastic marker | 1.30:1 | Backplate gap |
| Selection ring directly on a MeshCore marker | 1.04:1 | Backplate gap |
| Focus ring directly on a Meshtastic marker | 1.01:1 | Focus gap |
| Focus ring directly on an action fill | 1.31:1 | Focus gap |
| Selected row surface against a normal row | 1.19:1 | Leading selection bar |
| Hover surface against a normal row | 1.52:1 | Never the only cue |
| Neighboring signal steps | At least 1.19:1 | Labeled legend and value in text |
| Comparison chart series against the packets series | 1.09:1 | Different line and point patterns |

Disabled text measures 3.84:1 on a surface. WCAG exempts inactive controls, but the reason a control is unavailable uses secondary text.

Decorative separators and chart grid lines are not controls or data marks. A new pairing, opacity, map tile, gradient, blend, disabled style, or overlay needs its own check; do not infer it passes from a color name. Direct/reported/route evidence lines and protocol markers also need contrasting backplates or halos over variable map imagery. The focus ring is an outline with an offset, which separates it from filled actions.

## Artifact checks

- Token JSON parses, aliases resolve without cycles, all declared palette values are valid opaque sRGB hex colors, and measured contrast pairs meet their stated thresholds.
- Local Markdown links in the design and architecture references resolve, PNG artifacts remain present, and required token groups and screen contracts are included.
- Project text uses no em dashes or trailing whitespace. These checks do not substitute for the application's future lint and build commands.

## Implemented browser evidence

The foundation application and isolated component catalog have compiled-browser checks for setup/access flows, native dialogs, shared event lifecycle, selected evidence, 320px reflow, reduced motion, and automated accessibility. See the foundation results and visual review.

The unified visualization results add real WebGL map/topology frames, preserved selection and filters, shared time, pause/resume, charts with table alternatives, 200% text resize, renderer failure and teardown, basemap recovery, and recorded query/render/bundle budgets. Compiled browser checks use synthetic PostgreSQL observations through the supported API. Actual screenshots support independent visual review. These results apply to the supplied fixture workflows, not every future screen or interaction state.

The forms and pages of all connections have [compiled browser cases](../../../tests/foundation/sources.spec.ts) against the real service: a server with an encrypted sign-in, a channel password, a failed test, and a revision conflict, watching a radio and giving it a place on the map, a failed module download, a radio that is saved turned off, and a MeshCore radio that is stored once through a lost answer. The [forms](../../../tests/foundation/source-forms.spec.ts) and [permissions](../../../tests/foundation/source-access.spec.ts) use made-up answers for the states that a test cannot produce. Contracts: [MQTT](../features/mqtt-sources.md), [direct radios](../features/direct-sources.md), and [MeshCore](../features/meshcore-sources.md). Pages pass automated accessibility checks and 320px reflow. No live broker, radio, or physical MeshCore acceptance is implied.

One additional [owned MQTT browser case](../../../tests/mqtt-browser/mqtt.spec.ts) passes against a real local broker and an empty compiled profile. It verifies the saved connection, explicitly enables the source, and observes fictional published metadata and coarse position appear through the collector, worker, API, and shared stream. The publisher, broker, credentials, application, and database belong only to that test deployment.

The [virtual node contract](../features/virtual-nodes.md) passes [compiled browser checks](../../../tests/foundation/virtual-nodes.spec.ts) for the lifecycle against the real service, both reviews, the lost radio, the paused notice, permissions, conflicts, and reflow at 320 pixels.

The [message contract](../features/messages.md) passes [compiled browser checks](../../../tests/foundation/messages.spec.ts) for reading, drafts, repeated requests, replies, every delivery state, storage choices, deletion, permissions, and reflow at 320 pixels. One check uses the real service, and the others use a mock of it.

The external correction record tracks the subsequent map-first shell, compact navigation and drawer, renderer, loading, state, and recovery checks. Its verification section owns their acceptance status; the [workspace reference](../2026-12-24-workspace-corrections/README.md) contains the corresponding compiled fixture captures.

## Not verified

The broader product checks below remain incomplete unless covered explicitly by the linked implementation records:

- Actual computed styles, composited contrast, text rendering, and all interactive states in a real browser.
- Keyboard completion, accessible names/roles, screen-reader announcements, focus management, and forced-colors behavior.
- Responsive layout, long strings, pseudo-localization, RTL composition, 200% text resize, 320px reflow, touch targets, and mobile keyboard behavior.
- Reduced motion, live pause/resume, chart/table alternatives, WebGL failure recovery, and resource cleanup.
- Visual regression snapshots, executable API contracts, performance budgets, and all formatter/lint/type/boundary/test/build checks for the selected stack.
- Real Tailscale endpoint creation, approval, name resolution, client protocol compatibility, source ownership, and cutover/rollback behavior.
- Ask mesh provider/tool/schema round trips, grounded-answer evaluation, permissions and export policy, cost reservations, weather provenance/joins, and the new panel's browser behavior.

Keep the fixture catalog and browser checks reproducible as feature-specific UI expands.


The [storage and history reference](../2026-12-24-storage-history/README.md) adds actual
compiled normal, unavailable, and restricted states. Its account route reuses the shared
primitives and remains separate from primary mesh navigation. The
M3d result records the current browser,
backend, review, and acceptance status. Controlled interface captures do not establish
production storage capacity or uninterrupted collection coverage.
