# Map traffic visibility

`Map legend` in the map toolbar explains the lines and holds the choice of which to see. The graph has the same button, `Graph legend`. The choices control the picture in the browser. The same connection and time filters still determine which observations feed it.

## The legend

1. The key has a sample of each line: `Your radios`, `A radio you open`, `Other radios`, `Over MQTT`, and `Traceroute in progress`. The graph leaves out the last two. Without a radio of the person's own, `Your radios` and its dots are absent.
2. One paragraph explains the width, the color of the dots, the question mark, and the cross, or the broken lines of the graph.
3. `Lines to show` has the switches `All known connections`, `Radio lines`, and `MQTT lines`. The last two are only on the map.
4. A status says how many of the known lines are drawn, also when a switch hides some, what to do when there are none, and whether the server sent only a part of the reports. A screen reader hears it after a choice and not after each update.
5. `Center on my radios` moves the map to every own radio that has a position, not closer than zoom 12, and closes the legend. It is not there without such a radio, and not in the graph.
6. `Reset` returns every switch to its default, and `Done` closes the legend.

The legend loads at the first use. If that fails, it says so and offers `Try again`. It stays inside the window at every size, and scrolls.

## All known connections

Until a person uses this switch, a map of up to 25 lines and a graph of up to 500 show every line. A larger one shows the lines of the person's own radios and of the opened one, the open line, and requested reports. The switch shows what is in effect. Using it stores the choice in this browser, and `Reset` returns to the automatic choice. The address does not hold it.

"Known" means the links in the chosen time range that match the current filters. The switch sends no request. At most 5,000 lines are drawn: own lines first, then those of the opened radio, the open line, and requested reports, then the rest.

On `Reported connections`, the switches are disabled and every connection that the radio reported is shown, also with `Radio lines` off.

## Radio and MQTT lines

The two switches are independent, and showing both is the default. Turning both off leaves the map and radio markers available.

[Simple first](../system/principles.md#1-simple-first) and [a map that explains itself](../system/principles.md#6-a-map-that-explains-itself) guide the compact toolbar. Use the existing controls, tokens, and hover and focus tooltips. The [evidence rules](../system/principles.md#7-say-only-what-is-known) and [observation contract](../../architecture/unified-observation-model.md) govern the distinction between radio and MQTT hops. Where evidence has no measured signal, the existing display retains that uncertainty.

When only one type is selected, draw its known paths, including an MQTT hop whose pair also has radio evidence. With both types selected, keep the established preference for measured radio evidence on a shared pair. The line inspector describes the evidence for the line drawn. Unclassified paths in ordinary traffic appear when both types are selected. Traceroute playback draws the radio and MQTT hops under any switch combination. Links confirmed by [requested neighbor reports](manual-commands.md#requests-and-evidence) also stay visible, with their usual signal widths and the traceroute fade window. Rule captions follow the request and answer, independently of the drawn paths.

The switches use browser-local storage with both types as the fallback. Changes to the switches repaint the current map even when live updates are paused. Compact toolbars use a row where there is too little room to stack the controls.

Verify all four combinations with fictional links and a mixed traceroute. Check pausing, keyboard navigation, dismissal, hover help, compact layouts, both themes, and forced colors. The list and radio details remain available to people who use the structured alternatives.
