# Map traffic visibility

The map toolbar is the home for choosing which traffic lines to see. One control offers independent Radio and MQTT choices. Showing both is the default. Turning both off leaves the map and radio markers available. The choices control the picture in the browser. The same connection and time filters still determine which observations feed it.

[Simple first](../system/principles.md#1-simple-first) and [a map that explains itself](../system/principles.md#6-a-map-that-explains-itself) guide the compact toolbar. Use the existing controls, tokens, and hover and focus tooltips. The [evidence rules](../system/principles.md#7-say-only-what-is-known) and [observation contract](../../architecture/unified-observation-model.md) govern the distinction between radio and MQTT hops. Where evidence has no measured signal, the existing display retains that uncertainty.

When only one type is selected, draw its known paths, including an MQTT hop whose pair also has radio evidence. With both types selected, keep the established preference for measured radio evidence on a shared pair. The line inspector describes the evidence for the line drawn. Unclassified paths in ordinary traffic appear when both types are selected. Traceroute playback draws the radio and MQTT hops under any switch combination. Links confirmed by [requested neighbor reports](manual-commands.md#requests-and-evidence) also stay visible, with their usual signal widths and the traceroute fade window. Rule captions follow the request and answer, independently of the drawn paths.

The switches and Reset use browser-local storage with both types as the fallback. Changes to the switches repaint the current map even when live updates are paused. Compact toolbars use a row where there is too little room to stack the controls.

Verify all four combinations with fictional links and a mixed traceroute. Check pausing, keyboard navigation, dismissal, hover help, and compact layouts. The list and radio details remain available to people who use the structured alternatives.
