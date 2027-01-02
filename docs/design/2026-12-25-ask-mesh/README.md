# Ask mesh design reference

The captures come from the compiled application on December 25, 2026. All nodes, sources, places, and amounts are fictional. The answers come from a mock of the service. The facts, comparisons, and patterns come from the fixture data.

| Capture | Shows |
| --- | --- |
| [New question](panel-new.png), [preview](panel-preview.png), and [answer](panel-answer.png) | The panel beside the map, from the question to the answer, with the exact text that would leave the system. |
| [Evidence on the map](panel-reveal.png) | A node that a finding names, opened from the panel. |
| [Page](page-answer.png) and [findings](answer-findings.png) | The same conversation as a page, with evidence, limits, and what would help. |
| [Rule draft](rule-draft.png) | A suggested rule as an inactive draft in the rule builder. |
| [Summary](facts-summary.png), [comparison](facts-comparison.png), [changes](facts-changes.png), [patterns](facts-patterns.png), [connection](facts-link.png), and [weather](facts-weather.png) | The calculated facts. They need no model provider. |
| [Settings](settings.png) | The provider, its key, the budgets, and the weather sites. |
| [Waiting](waiting.png), [blocked](blocked.png), [refused](refused.png), and [failed](failed.png) | A question in progress, and three questions without an answer, each with what to do next. |
| [Answer](answer-320.png) and [panel](panel-320.png) at 320 pixels | The narrow layouts. |
| [Answer](answer-zoom-200.png) and [panel](panel-zoom-200.png) at 200% zoom | The layouts after a path with the keyboard alone. |

`tests/foundation/analysis.spec.ts` creates these captures again in the ignored review cache, and checks each state for accessibility problems and sideways scrolling.

See the [feature reference](../features/mesh-analysis.md) for behavior, and the [service guide](../../../backend/ANALYSIS.md) for limits, budgets, and what leaves the system.
