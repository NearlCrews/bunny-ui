# Ask mesh and weather analysis

Prepared December 23, 2026. AI-assisted mesh Q&A, weather context, and historical/pattern analysis are confirmed requirements. This feature record applies the [extension contract](../system/extensions.md). The visual direction remains the approved dark workspace. [Architecture](../../architecture/mesh-analysis.md), [research](../../research/2026-12-23-ai-and-weather.md), and [mockup prompt](../2026-12-23-mesh-analysis/prompts.md) provide the implementation handoff.

## User task and home

Ask a question about the visible mesh, investigate a changed node/link, compare historical periods, or explore a plausible weather association without losing the map and its evidence. Provide an `Ask mesh` utility action in the shell and `Explain this` in relevant node/link/chart menus. Keep the existing five primary navigation items. Analysis is a contextual workspace tool, not another always-open dashboard.

An analysis panel uses the shared trailing-panel slot, replacing the selection inspector or `Messages` panel while open and preserving any unsent drafts in session state. Closing it restores the prior inspector selection and drawer state. Its evidence references open the shared drawer with the cited rows highlighted. `Expand analysis` navigates to `/analysis` or `/analysis/{threadId}` for longer comparisons, with an explicit return to the source view. Changing a thread's scope does not silently change global map filters.

## Visual reference

![Ask mesh panel with a directional link investigation, weather context, uncertainty, and cited evidence](../2026-12-23-mesh-analysis/ask-mesh.png)

This image was generated with the built-in image tool using the approved map and traffic references. All geography, weather, measurements, counts, and answers are fictional. It demonstrates composition, not a real analysis, working controls, validated fixture dataset, or a provider/model choice. The generated image's amber selection details and lavender precipitation bars do not override semantic color roles: implementation uses jade selection and `chart.weather` / `chart.comparison` series with distinct bar or line patterns, reserving protocol colors for protocols.

## Scope and authority

Support all permitted Meshtastic and MeshCore observations, including unmanaged and MQTT-only nodes, while keeping protocol/network identities and evidence separate. The assistant knows only what configured sources have observed. It cannot claim complete mesh coverage or merge nodes by name.

The scope bar shows All filtered nodes, Selected node, Selected link, or Explicit set; source/network filters; the requested time range; Live snapshot, Paused, or Historical; and the actual cutoff. Ask submission resolves a fixed snapshot with per-source freshness. Follow-ups retain it. `Refresh context` starts a new scoped run and labels the newer cutoff; an earlier answer never updates silently.

The first assistant has read-only tools. API permission controls apply to every tool, answer, evidence click, saved report, and thread access. Cloud inference/export is a separate capability. Missing access is explained without leaking the restricted object's content. Draft rules use the existing reviewed builder, not an action disguised as a conversational response.

## Shared primitives and additions

Reuse App shell, Inspector, Evidence drawer, Field, Button, Tabs, Notice, Signal chart, Capability row, Rule outcome, and Retention summary. Use existing text, background, selection, focus, and chart roles. No AI-specific palette, mascot, gradient, or attention animation is added.

| New composition | Contract |
| --- | --- |
| Analysis scope bar | Pinned selection, range, cutoff, filters, and explicit refresh. Text wraps or opens a scope sheet on compact screens. |
| Answer finding | Short statement, type label, evidence references, coverage, and limitations. Types are Observed, Association, Hypothesis, and Forecast context. |
| Evidence citation | Focusable button/link with a descriptive accessible name such as `View evidence E1: reported SNR at Lake Relay`. Opens the authorized evidence drawer or source product details. |
| Analysis progress | Durable run state, elapsed time, cancel action, and bounded stage summaries. No invented thinking transcript or exposed hidden reasoning. |
| Data-sharing disclosure | Human-readable summary of exported categories, redactions, and weather-location policy; fuller manifest and provider/usage details are expandable. The exact payload can be previewed before sending and reviewed afterward. |
| Suggested next step | Local filter/compare navigation or a visibly inactive draft action. Changing a radio or enabling a rule always leaves analysis for the normal operation review. |

Every numerical claim identifies its unit, interval, and relevant count. Metric and chart values come from validated fact references. The model's prose does not supply independent data series. Findings include visible limitations close to the conclusion, not hidden behind a decorative confidence score.

## Core flow

1. Open `Ask mesh` from the map or `Ask AI about this` from a selected link. Initialize a labeled scope and suggest a few relevant prompts without automatically making a cloud request.
2. Enter a question. Before sending, show a concise persistent export-policy summary such as `Summaries only; message content excluded`. `Preview data to send` shows the exact outbound payload without sending it. If inference is not configured, show `Set up analysis` linked to its settings.
3. Submit. Create a durable run, freeze context, validate permissions/policy/budget, and show named progress stages. Collection and ordinary browsing continue.
4. Present the validated answer with Observed findings, Weather context when relevant, Uncertainty, and Next steps. Render shared charts and tables from cited facts. Expose the actual provider/model, usage or pending estimate, and cutoff in details.
5. Open evidence to inspect source rows, metric definitions, sample/attempt counts, gaps, weather product type, and time information. Preserve the answer and question while navigating.
6. Ask a follow-up, compare another period, or refresh the snapshot explicitly. Save a report only through the supported API. Saved output retains its cutoff and evidence availability status.

Starter prompts include `What changed since yesterday?`, `Which reported links weakened this week?`, `Is this node missing or is its source disconnected?`, `Does this pattern recur at the same time of day?`, and `Could weather help explain this link change?`. Questions with a missing denominator or insufficient history receive the useful facts that exist and an explanation of what cannot be determined.

## Weather and pattern investigation

The weather comparison uses aligned time axes for the directional metric and weather series, with labeled units and visible gaps. Mark configuration/source changes on the same timeline. Selecting a period updates a local comparison draft; `Apply to workspace` is an explicit action.

Weather facts display Observed station, Forecast, or Reanalysis, plus provider/model, spatial match, valid time, issue/run time when applicable, and acquisition time. A grid is not an on-site sensor. A recent period with delayed archive coverage reads `Weather history not available yet`; it is not filled with zeros. Unknown radio location or mobile position history produces an unavailable or approximate-site explanation.

Use ordinary language such as `Rain overlapped the decline. Cause is not established. A settings change and a collection gap also occurred.` A link being wet during a weak-signal interval does not justify `Rain caused a 2.6 dB loss`. The fictional mockup illustrates this distinction without asserting a real effect.

Pattern results name the compared cohorts, baseline, usable windows, sample counts, coverage, and method. Show hypotheses and alternate explanations beside the results. A forecast concern is a labeled scenario supported by input products and site context; no unsupported outage probability or universal weather-impact badge is displayed.

## Saved briefings and rule drafts

Saved investigations retain scope and query definitions separately from generated prose. A [summary schedule](scheduled-summaries.md) is opt-in and uses the existing schedule calculations, scoped permissions, and provider policy. Its monthly budget is separate from Ask mesh. A mesh health summary can summarize new deterministic findings since its previous cutoff. No per-packet model call or unbounded automatic conversation is created. By default, reports stay in BunnyUI. External notifications require a separately configured channel.

`Draft a rule` proposes schema-valid fields in the normal rule builder and shows a diff or new draft. Validation, preview, capability checks, and activation remain explicit. A drafted traceroute rule does not execute a traceroute. The assistant cannot extend the rule engine's permissions, traffic budget, or data export by phrasing a recommendation as an instruction.

## Failure and partial states

| State | User-visible behavior |
| --- | --- |
| AI disabled or not configured | Explain the missing provider setup; existing statistics and weather evidence remain accessible. |
| Queued, collecting, waiting for weather, analyzing, validating | Show real stage progress and cancel where possible; coalesce announcements. |
| No data or filtered empty | Explain the scope and offer scope/filter changes without inventing an answer. |
| Incomplete coverage or stale source | Preserve useful findings with per-source age/gaps and a limitation near the answer. |
| Insufficient attempts/history | Explain that loss, availability, or a pattern cannot be estimated reliably from current evidence. |
| Weather unavailable or delayed | Answer the mesh portion and identify the missing weather product/window. |
| Invalid evidence or malformed model output | Keep the result incomplete, use bounded repair if allowed, then offer retry or the raw application findings. |
| Permission denied or access changed | Stop access and redact/remove now-inaccessible content in the UI; do not replay a cached private answer. |
| Budget/rate limit, policy mismatch, or provider outage | Show an actionable inline reason; no silent policy relaxation or paid escalation. |
| Canceled or unknown upstream result | Stop future work, preserve available run metadata, and explain that already-sent inference may still incur cost. |
| Raw source detail expired | Keep permitted retained facts labeled with their cutoff and original derivation; do not offer a broken full-detail claim. |

## Layout and accessibility

Use the shared panel geometry with an analysis-specific preferred width of 32rem, bounded from 24rem to 36rem only when at least 36rem of main workspace remains. Otherwise use an overlay or full analysis view. Do not squeeze both a standard inspector and an analysis panel beside the map. Compact layouts show one sheet/detail view, with scope controls and the question field usable above the on-screen keyboard.

Opening the nonmodal desktop panel moves focus to its heading or input after an explicit user action; it does not trap focus. A compact modal sheet uses the existing focus trap/restore behavior. Escape closes the topmost overlay without discarding a question. Evidence navigation has a return-to-answer action. The composer has a persistent label and uses at least `1rem` (`16px`) input text on compact and coarse-pointer layouts; Enter inserts a newline and a visible Send button submits, with an optional documented Ctrl/Cmd+Enter shortcut.

Announce stages and completed blocks through a stable polite region. Do not announce token-by-token updates or auto-scroll while the user is reading older content; show a new-content affordance instead. Charts have summaries and tables; citations have names independent of bracket shorthand. Follow reduced-motion, reflow, focus, touch-target, and color-contrast requirements from the shared system.

## Built in milestone 6

The [analysis guide](../../../backend/ANALYSIS.md) describes the service. These parts of the screens differ from the design above:

| Design | Built | Reason |
| --- | --- | --- |
| Evidence opens rows of the shared drawer | Evidence opens the calculated fact with its samples, window, and method. `Show on the map` leads to the node or link | An answer cites a calculated value, and no row of the drawer holds it |
| A scope of explicitly chosen nodes | All filtered nodes, one node, or one link | No query accepts a list of nodes |
| One chart for the signal and the weather | One small chart for each measure, on the same time axis, and a table | Two scales in one chart suggest a relation that nobody measured |
| Stages for collecting and weather | Waiting, asking, calculating and checking, and the end states, read every 1.5 seconds | The other stages last a few milliseconds |
| Saved reports, briefings, and feedback | Not built | The owner moved briefings to a later milestone. Threads keep their answers for 90 days |
| `Ask AI about this` in the menus of nodes, links, and charts | In the inspector of a node or a link, not in charts | A chart covers many nodes, and the scope of a question is all filtered nodes, one node, or one link |
| Selecting a period in a chart, and `Apply to workspace` | Not built. The scope bar offers fixed periods and the period of the workspace | The period selector gives the same scope, and also works from the keyboard |
| Weather from an observed station | Not built. Weather is a forecast or a reanalysis, and says so | The weather provider supplies no station records |
| A place for the weather from its coordinates | Where an own radio is, a town, or coordinates. See [Adding a place](#adding-a-place-for-the-weather) | Few people know their coordinates, and BunnyUI often knows where the radio is |
| A proposed rule with chosen fields | A rule template and, when the question names one, a node | The person sets the values in the rule builder |

## Changed in milestone 6a

`Ask` is one of the four places, and the page of a question stays in the panel beside the map. Stage 5 changed the order, not the rules:

- The page starts with up to three questions that BunnyUI can answer, and a field for others. A question is about every radio. `Ask AI about this` and an explicit choice under `Advanced: what Ask reads and sends` limit it to what the map shows. A press on one of them asks it, and keeps text that was already typed.
- The answer and what it does not show come first. `The facts behind this answer` opens the findings, the evidence, the charts, the limits, and the next steps. A press on a citation opens them at the right place.
- The scope, `Preview data to send`, the provider, the model, the budget, and the calculated facts are under `Advanced: what Ask reads and sends`. Above the questions, one sentence names the provider, what leaves BunnyUI, the nicknames for the radios that BunnyUI knows, and the most that a question can cost.
- Without a provider, the page names the step that is missing instead of a disabled field.

Facts without a model are at `/analysis/facts`. At `/settings/analysis`, administrators add the OpenRouter key and turn questions on. Weather is a second switch, with a list of places. The model, the budgets, and what leaves BunnyUI are in its advanced section. Saving a key or a place turns nothing on.

### Adding a place for the weather

`Add a place` asks one question, `Where is it?`, and shows only the fields of the chosen way:

1. `Where my radio is`, with the name of the radio. It is chosen already, and the place and a name are filled in, so `Add place` is the only step. Several own radios with a place are several choices. Nothing leaves BunnyUI for this step.
2. `A town or city`, with one field and `Look it up`. The person picks from a short list. A single result is chosen already. This way comes first when no own radio has a place.
3. `Coordinates`. It is the last visible choice and not in an advanced section, because the ways exclude each other: a person picks one of them, and does not add coordinates to a town.

The words of a lookup go to Open-Meteo only after a press on the button, and the page says so beside it. The [analysis guide](../../../backend/ANALYSIS.md#adding-a-place) has the limits.

| State | What the page does |
| --- | --- |
| The radios are being read | Says so, for at most 10 seconds |
| The radios cannot be read | Says so, and offers the two other ways |
| No town found | Says what to try at the field, and moves the focus there |
| The lookup failed | Says what to do, and keeps the focus on the button and the words in the field |
| The name is in use | Suggests a name that is free. A name that the person typed stays |

## Acceptance and open limits

Use deterministic fixtures for current-mesh Q&A, one-way link evidence, duplicates, zero values, period comparisons, weather provenance/gaps, conflicting configuration changes, unauthorized content, injected text, canceled runs, exhausted budgets, expired source details, and rule drafts. Add catalog examples for the compositions and each meaningful state, with frozen clocks and synthetic data.

Pass the [architecture evaluation gates](../../architecture/mesh-analysis.md) before choosing the production model. Verify the panel, evidence navigation, copy, scope changes, live cutoff, keyboard behavior, and compact layout in a real browser. The mockup establishes the design. The milestone 6 record holds the evidence for the implementation.
