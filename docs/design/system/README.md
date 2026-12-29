# BunnyUI design reference

Version 2, approved by the owner on December 26, 2026. **Start with the [design principles](principles.md).** They apply to the whole project, they decide when documents disagree, and each one names its basis in the [source list](sources.md).

The owner tested the first version of the interface on December 26 and found it too busy for a new user. They chose a simpler direction: the map fills the window, one floating panel holds everything else, setup is guided, and details stay in a collapsed section. The [chosen design](../2026-12-26-simple-first/index.html) shows it. It replaces the direction of December 23, which had an inspector, a toolbar, and an evidence drawer around the map.

The application follows this design since milestone 6a. [Where the application differs](#where-the-application-differs) lists the exceptions.

## Source of truth

| Reference                                                                   | Owns                                                                                                                      |
| --------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------- |
| [Design principles](principles.md) | The rules for every screen, the default settings, the screen check, and the test with people. |
| [Sources](sources.md) | What each rule is based on, where sources disagree, and what was not found. |
| [Chosen design](../2026-12-26-simple-first/index.html) | A clickable mockup with fictional radios, for wide windows and phones. |
| [Branding](../branding/README.md) | Current application and internal names, selected Relay Rabbit logo direction, and the interim mark. |
| [Foundations](foundations.md)                                               | Visual hierarchy, color roles, type, space, layout, responsive behavior, iconography, and motion.                         |
| [Design tokens](tokens.json) and [themes](themes/index.json) | Shared sizes, type, layout, motion, and palette, and the colors and shadows of each theme. |
| [Measured contrast](contrast.md) | The lowest contrast of each pair in each theme, generated from the theme files. |
| [Components](components.md)                                                 | Reusable primitives, data presentation, controls, states, keyboard behavior, and feature composition.                     |
| [Workflows and screen contracts](workflows.md)                              | Navigation, shared workspace context, map/topology/traffic/rules/sources, messaging, settings, and Tailscale publication. |
| [Feature extension contract](extensions.md)                                 | How new core and plugin features enter the interface, required design evidence, and regression gates.                     |
| [Verification](verification.md)                                             | Measured declared contrast pairs, artifact checks, and work that remains for the running application.                     |
| [Workspace correction reference](../2026-12-24-workspace-corrections/README.md) | Layout of the first version, with measured geometry and captures. |
| [Unified observation workspace](../features/unified-workspace.md)           | Implemented map, topology, traffic, shared selection/filter/time, and evidence semantics.                                 |
| [MQTT sources](../features/mqtt-sources.md)                                 | Disabled source setup, write-only replacement, revision-bound checks, remote enrollment, and collected node data.         |
| [Direct radio sources](../features/direct-sources.md)                       | Explicit radio identity, disabled setup, transport-specific handoff, and separate transport health.                       |
| [Identity and manual diagnostics](../features/manual-commands.md) | Trust review, reversible links, explicit physical senders, shared queue control, and honest response evidence, with [compiled references](../2026-12-24-manual-commands/README.md). |
| [Phone app](../features/virtual-nodes.md) | The single step to use a phone, virtual nodes as its endpoints, the review of who can reach them, connected apps, and refused requests, with [compiled references](../2026-12-24-virtual-nodes/README.md). |
| [Tailscale names](../2026-12-25-tailscale-names/README.md) | Publication, name changes, provider settings, and failure states in `Phone app`. |
| [Messages](../features/messages.md) | Conversations, delivery evidence, storage choices, deletion, and later decoding, with [compiled references](../2026-12-25-messages/README.md). |
| [Scheduled summaries](../features/scheduled-summaries.md) | Approved and not built: schedules from a sentence or a form, sharing switches, summaries of conversations and of the mesh, and phone push. |
| [Packet view](../features/packet-view.md) | Notable packets that travel over the map, and traced routes there and back, with mockups 32 to 35. |
| [MeshCore sources](../features/meshcore-sources.md)                         | Full public-key identity, companion and repeater modes, partial capture, unknown signal, and status-only coverage.          |
| [Storage and history](../features/storage-and-history.md) | Storage pressure, exact summaries, bounded exports, and retention states, with [compiled references](../2026-12-24-storage-history/README.md). |
| [Tailscale integration design](../../architecture/tailscale-integration.md) | Native named virtual-node endpoints, ownership boundaries, API coverage, and migration gates.                             |
| [Ask mesh feature](../features/mesh-analysis.md)                            | Contextual Q&A, historical comparisons, weather context, cited findings, and bounded rule drafts, with [compiled references](../2026-12-25-ask-mesh/README.md). |
| [Mesh analysis architecture](../../architecture/mesh-analysis.md)           | Typed evidence tools, provider/weather boundaries, privacy/budgets, and evaluation gates.                                 |

The [principles](principles.md) decide how a screen looks and behaves. The feature contracts still decide what a feature does: its states, permissions, evidence, and safety rules. Where a feature contract describes a header, a toolbar, an inspector, a drawer, or a legend, the table of functions names the new place. A new feature starts with the [extension contract](extensions.md).

## Where the application differs

Every screen was measured on December 27, 2026. The record of the close has the counts, and the browser tests repeat the check.

| Principle | Difference | Reason |
| --- | --- | --- |
| [1](principles.md#1-simple-first) | In Ask, each fact behind an answer has a closed part of its own inside the section of the facts. | A reference in an answer opens one fact. Without its own part, the reference would open a page of values. |
| [1](principles.md#1-simple-first) | `Earlier questions` in Ask has its own section on the new question page. | Opening an earlier conversation is separate from choosing what to send with a new question. Keeping both collapsed gives the question field room on a phone. |
| [1](principles.md#1-simple-first) | `Write to one radio` on Messages stands beside the advanced section. | It starts a message and is not a setting. |
| [2](principles.md#2-guide-every-setup) | The forms with every setting, under `Set up by hand`, are above the limit of a setup step. | They are for people who know the values. The guided steps are the normal way. |

## Maintenance

Change a rule in the principles first, then in the document that has the details, then in the application. Keep the component catalog, with its fixed fictional data, as the working example of each component and state. Every [theme](foundations.md#themes) needs a value for each color role and its own contrast checks.
