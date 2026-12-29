# Rendering compatibility sample

This isolated milestone 0 sample uses Svelte 5, MapLibre GL JS 6, Sigma 4, and Graphology. It resolves the project's semantic design tokens directly from the design reference. It has no backend, radio, broker, weather, model, tailnet, or external basemap dependency.

The deterministic fixture contains 5,000 nodes and 10,000 directional links, split into independent Meshtastic and MeshCore components. Its first 1,000 nodes share 50 coordinates. All names, positions, sources, signal values, and timestamps are synthetic. The fixture is frozen at December 23, 2026, 00:00 UTC.

Use the Map and Topology radio controls to switch real renderers. The default shows links for the selection; `Show all links` renders the dense growth fixture. Node search and bounded pagination provide a structured alternative. Selecting a node updates its inspector and directional evidence table. SNR remains receiver-specific, and a reported neighbor names its reporting receiver.

## Browser contract

The rendering surface exposes `data-renderer`, `data-phase`, `data-ready`, `data-webgl2`, `data-node-count`, and `data-link-count`. The last two describe the complete fixture, not the completed rendering result. `data-rendered-revision` and `data-visible-link-count` acknowledge the latest applied selection after its rendered frame. The revision starts at zero and becomes one after the initial completed frame; changing the selection or link filter advances it only after the latest data has rendered. Duplicate requests do not advance it. A remount starts a new sequence.

The visible-link count describes enabled link-layer entries, not the subset intersecting the viewport. Map acknowledgments wait for all GeoJSON source updates, a subsequent render, and idle. Stale asynchronous updates cannot acknowledge a newer request. Topology counts the renderer's visible edge display data after rendering. Both require an actual active `WebGL2RenderingContext` instance. A request sets ready false while retaining the previous completed revision and count. Failure remains failed for that mounted renderer; switching away and back retries with a new instance. Constructor failure leaves the structured data available. Switching views destroys the previous renderer and its resources.

The sample has no tile or font network requests. Browser checks should reject unexpected requests and exercise view switches, repeated mounts, node selection, pagination, the dense-link layer, keyboard controls, and compact widths. Software WebGL establishes compatibility only; record hardware and frame measurements before setting production budgets.

## Deliberate experiment limits

This is not the milestone 2 visualization implementation. The topology uses deterministic positions, without a layout worker. Its arrows distinguish direction, while the table names evidence types; reported-neighbor dash patterns are implemented only on the map. Map clusters do not yet show protocol counts, open a chooser, or zoom on activation. An overlapping marker hit announces that the node list is required rather than silently choosing a node. The map has no geographic basemap or attribution because all content is generated locally. Forced-colors canvas rendering, full cluster interaction, incremental event application, and production performance budgets remain later acceptance work.

The root toolchain owns install, lint, type, build, and browser commands. This folder does not install a separate dependency tree.
