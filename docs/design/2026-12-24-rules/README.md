# Automation rules design reference

Status: accepted M4b interface under owned synthetic verification. The captures come from the
compiled fixture on December 24, 2026. All names, nodes, and results are fictional.

| Capture | Shows |
| --- | --- |
| [Templates](templates-1440.png) | Ten starting points and an empty rule. Each one opens as a draft. |
| [Editor](editor-1440.png) | The list, the `When`, `If`, and `Then` groups, the limits, and a problem beside its field. |
| [Dry run](preview-1440.png) | The next five times of a schedule, and what the rule would do each time. |
| [Nested conditions](conditions-1440.png) | A group inside a group, and the same definition as JSON. |
| [Airtime review](enable-review-1440.png) | The estimated sends and airtime before a rule can transmit. |
| [Run history](history-1440.png) | What each run decided, the reason for a skip, and the next possible time. |
| [Automation settings](automation-1440.png) | The pause for all rules, and both airtime budgets. |
| [Attention](attention-1440.png) | Current problems and rule notices in the header. |
| [Compact list](list-360.png) and [compact editor](editor-360.png) | Separate routes at 360 pixels, with the preview as a tab. |
| [Compact Attention](attention-360.png) | The same items inside the menu. |
| [List](list-zoom-200.png) and [editor](editor-zoom-200.png) at 200% zoom | Reflow without sideways scrolling. |

`tests/foundation/rules.spec.ts` creates these captures again and checks each state for
accessibility problems and sideways scrolling. The captures do not show that a real radio
sent anything.

See the [feature reference](../features/automation-rules.md) for behavior, and the
[service guide](../../../backend/RULES.md) for limits.
