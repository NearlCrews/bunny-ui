# BunnyUI feature mockups

The PNGs and saved prompts were created under the former HopTrellis branding and remain layout references. BunnyUI is the current application name; these historical artifacts have not been rebranded.

Prepared December 23, 2026. Six high-fidelity screens expand Signal Studio's dark style with Trellis Workbench's collapsible evidence drawer. The owner approved the overall direction. The [design system reference](../system/README.md) defines reusable tokens, components, behaviors, and extension rules for implementation.

All nodes, locations, messages, counts, and measurements are synthetic. These are static image mockups, not working or browser-verified interfaces. They were created with the built-in image generation tool; the [exact generation and correction prompts](prompts.md) are saved here.

The subsequent [Ask mesh mockup](../2026-12-23-mesh-analysis/README.md) shows the AI/weather analysis extension within the same workspace. Its [feature contract](../features/mesh-analysis.md) governs how it composes with the existing inspector and evidence drawer.

## Screen index

| Screen | What it demonstrates |
| --- | --- |
| [1. Unified map](01-unified-map.png) | All observed networks in one workspace, protocol filters, a contextual link inspector, and a collapsible evidence table. |
| [2. Topology](02-topology.png) | Directional links, separate Meshtastic and MeshCore clusters, Neighbor Info provenance, and a request for fresh evidence through a supported source. |
| [3. Link diagnostics](03-link-diagnostics.png) | Receiver-specific SNR history, evidence age, a sample window, and an explicit absence of reverse-link evidence. |
| [4. Traffic and statistics](04-traffic-history.png) | Deduplicated logical traffic versus reception observations, protocol activity over time, reception paths, and retention visibility. |
| [5. Automation rules](05-rule-builder.png) | When/if/then rules, response templates, source eligibility, cooldowns, retry limits, and a dry-run preview before activation. |
| [6. Sources and remote nodes](06-remote-node-setup.png) | Local and remote source inventory, MQTT node enrollment, operation-specific command capabilities, delivery stages, and virtual-node sessions. |

## Recommended interaction model

Use the unified map as the landing workspace. Keep network, protocol, source, selection, and time filters consistent when moving to topology or traffic. A selected node, link, packet, or rule opens a contextual inspector. The bottom evidence drawer expands when comparison or provenance is needed and collapses to reclaim the workspace.

Keep source setup and routine automation maintenance in dedicated views. Bring supported commands into the selected object's inspector so an observed remote node does not require a separate management dashboard. Every operation uses the same supported API as external clients.

Amber and lavender distinguish protocols. The design reference separates selection into a jade indicator so it stays distinct across protocols. Pair color with labels, marker shapes, and line patterns, and verify contrast in implementation. Mobile layouts should show one inspector or drawer at a time, with row details replacing dense desktop tables. Keyboard access, visible focus, reduced motion, empty states, source failures, and stale evidence remain required implementation work.

## Evidence rules for implementation

- If Lake Relay reports hearing North Ridge, the reception direction is North Ridge to Lake Relay. Neighbor Info SNR belongs to that reported reception, not the outer packet that carried the report.
- Preserve measured reception, reported neighbor, traceroute, and inferred relationship as distinct evidence types. A traceroute hop demonstrates an observed route outcome; it is not a generic RF strength measurement. An inferred row must not acquire a synthetic SNR because a mockup contains a number.
- Draw reverse arrows only with independent reverse-direction evidence. Keep Meshtastic and MeshCore RF graphs separate unless an explicitly typed, supported relationship exists.
- Separate source availability, node freshness, and operation-specific command capability. A broker acknowledgment or gateway acceptance does not prove radio transmission, response, or configuration change.
- Count logical traffic separately from observations of that traffic. Display time windows, provenance, gaps, and retention completeness alongside statistics.
- Treat visible values and names as layout examples. The screens do not form a validated shared fixture dataset, and a repeated fictional name does not establish cross-protocol identity.

## Known conflicts: the written contract wins

The images were generated before some contracts were written. Do not copy these details.

| Image | Do not copy |
| --- | --- |
| 1. Unified map | The neighbor report drawn as a solid amber line; the same dash for reported and inferred links; an SNR on an inferred row; the MQTT source drawn as a map object with an edge; MeshCore circles instead of diamonds; amber selection; counts without a time window; duplicate `Demo data` controls in place of header collection health and toolbar time mode |
| 2. Topology | A solid line for a traceroute hop; double-headed arrows; edges without an arrowhead; MeshCore circles; `Observed through`, `client feed`, and `Transport: Serial/BT` instead of `Heard by`, `Source`, and separate `Connection` filters; Neighbor Info timestamps 40 seconds apart; missing collection health and time mode |
| 3. Link diagnostics | `Live` shown together with `Demo data`; a solid line for a reported link; the same dash for measured and inferred; neighbor reports minutes apart. Firmware sends them at most every 4 hours, so a real day has about 4 to 6 |
| 4. Traffic | `No data gaps` as a general claim; `Unique packets`, `Reception observations`, `Received through`, and `Transport breakdown` instead of `Packets`, `Receptions`, `Heard by`, and `Connection`; outer-packet MQTT reception of a Neighbor Info packet labeled `Reported` SNR; amber selection; protocol colors on the connection breakdown |
| 5. Rules | `Live`, `Demo data`, and `paused` at the same time; `Favorite-node statistics` instead of `Watched`; amber primary button instead of jade `action.fill`; no `Enable rule` action or inline validation state |
| 6. Sources | One green dot as the source status; a watched node listed as a source; `Broker delivered` instead of `Broker accepted`; `Verified gateway path` without naming the network's `Command radio` and beside an unused `Verify command path`; `Mobile app access` and port `4405` instead of `Virtual node` on port `4403`; another source's virtual node inside this detail |
| Ask mesh | Amber for the SNR series; lavender for precipitation; 184 neighbor reports in 7 days, which is more than four times the firmware maximum; no search or collection state in the header |

## Gallery

### 1. Unified map

![Unified map with a link inspector and evidence drawer](01-unified-map.png)

### 2. Topology

![Directional topology with separate protocol clusters and report provenance](02-topology.png)

### 3. Link diagnostics

![Directional link diagnostics with SNR samples and supporting observations](03-link-diagnostics.png)

### 4. Traffic and statistics

![Traffic history separating unique traffic and reception observations](04-traffic-history.png)

### 5. Automation rules

![Automation rule editor with conditions, actions, limits, and a dry-run preview](05-rule-builder.png)

### 6. Sources and remote nodes

![Remote MQTT node setup with command capabilities and delivery status](06-remote-node-setup.png)
