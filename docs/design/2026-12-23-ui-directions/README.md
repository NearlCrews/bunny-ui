# BunnyUI UI directions

The PNGs and saved prompts were created under the former HopTrellis branding and remain layout references. BunnyUI is the current application name; these historical artifacts have not been rebranded.

Prepared December 23, 2026. Three high-fidelity layout concepts generated with the built-in image generation tool. All names, locations, activity, measurements, and counts in the images are synthetic. These are visual references, not running or browser-verified interfaces.

| Direction | Reference | Main idea | Tradeoff |
| --- | --- | --- | --- |
| A. Field Atlas | [Concept image](a-field-atlas.png) | Light cartographic workspace, searchable node index, slim inspector, and a traffic ribbon. | Familiar and easy to scan; permanently open side panels reduce map area on smaller screens. |
| B. Signal Studio | [Concept image](b-signal-studio.png) | Dark map, contextual signal/activity inspector, and a prominent traffic timeline. | Strong fit for continuous monitoring and diagnostics; terrain detail needs careful contrast and density tuning. |
| C. Trellis Workbench | [Concept image](c-trellis-workbench.png) | Expansive map with a docked table for links, traffic, nodes, and rules. | Best for inspecting evidence and comparing rows; the selected-node popover can obscure map content. |

The initial recommendation was B for the main monitoring workspace, with C's resizable evidence drawer as an optional panel. The owner subsequently approved this combined direction after reviewing the expanded feature mockups. Theme and layout are separate choices; adopting a dark reference does not preclude an accessible light theme.

The recommendation is expanded into [six feature mockups](../2026-12-23-feature-mockups/README.md), covering the map, topology, link diagnostics, traffic, automation, and remote sources.

The [exact final prompts](prompts.md) are saved beside the images. Each direction was generated separately, and all three final artifacts were copied into this project.

## Common interaction requirements

- All configured observation sources are visible by default, including remote MQTT-only and unmanaged nodes.
- Keep geographic map and topology selection, logical network, protocol filters, source filters, and time range synchronized.
- Node selection opens contextual evidence and supported commands without forcing source-specific navigation.
- Keep traffic history easy to inspect and avoid turning source health into a wall of dashboard cards.
- Use explicit labels, shape/line patterns, keyboard access, visible focus, reduced motion, and measured responsive behavior.
- Virtualize long lists and update map/graph data incrementally. Stop renderer work when hidden and dispose workers, listeners, and WebGL resources when a view is removed.
- On phones, prioritize map plus one contextual drawer; evidence tables may switch to row detail views rather than preserving a cramped desktop layout.

## Semantic corrections required during implementation

The images explore layout, typography, and visual hierarchy. Their invented data does not define protocol behavior. In particular:

- A Neighbor Info reporter is a receiver of the neighbors it reports. The evidence table must clearly separate Reporter, Heard node, and reception direction; do not copy an ambiguous reporter-to-neighbor arrow from a mockup.
- Draw reciprocal link arrows only when independent evidence supports both directions. The double arrow in concept B is not an accepted bidirectionality rule.
- A node-level generic reported SNR is insufficient. The inspector must name the reporting/receiving endpoint, other endpoint, evidence type, sample window, and age.
- Do not draw RF edges across Meshtastic and MeshCore merely because the fictional map connects their markers. Inter-protocol relationships need a supported, explicitly typed basis.
- RF is an observation mechanism; TCP can carry a client connection, and MQTT can carry gateway reports. Replace any misleading exclusive transport classification in a mockup with filters that explain which axis they constrain.
- Node freshness is not proof of online command reachability. Replace unsupported online or signal-bar indications with evidence-backed status.
- Show measured command latency and outcomes only from real command evidence; any illustrated timing is placeholder data.
- The map's synthetic 284-node/612-link counts are layout examples, not performance results or the scope of the owner's current mesh.

## Selection

The owner approved the dark B direction with C's evidence drawer after reviewing the expanded feature mockups. The [design system reference](../system/README.md) is the implementation baseline. Original concepts remain historical references; image data and incidental styling do not override the written contracts.
