# Map link visibility

The shape of a link shows its evidence, its width shows signal strength, and its time label shows when it was observed. The [map principles](../system/principles.md#6-a-map-that-explains-itself) describe the link details available in the existing panel.

## Contrast and strength

| Evidence or signal                            | Base map line                |
| --------------------------------------------- | ---------------------------- |
| Strong radio signal, at least 0 dB SNR        | 5 px solid                   |
| Middle radio signal, -15 dB to below 0 dB SNR | 3.75 px solid                |
| Weak radio signal, below -15 dB SNR           | 2.5 px solid                 |
| Reported RF link with no measured SNR         | 3 px in neutral gray         |
| MQTT hop                                      | Violet dots, 3.8 px at neighborhood zoom           |

The combined map line uses the weaker of the latest available directional signals. Its details state which direction the measurement describes. A traced route uses each reported hop's own SNR as it plays and once it settles. The route's zoom-dependent base adjusts all its widths. A pending request and a hop through an unnamed radio use the existing broken pattern. [Meshtastic traceroute](https://meshtastic.org/docs/configuration/module/traceroute/)

A settled MQTT link uses 30% of its calculated stroke width at zoom 9.3 and below, 50% at zoom 10.15, and full width at zoom 10.86 and above. The map interpolates between those sizes and adds the same 2 px of casing on each side. Active traceroute playback uses the standard route widths for both transports.

The casing adds 2 px on either side of a full-width stroke and stays opaque in both themes. Packet playback can reduce the main stroke to 82% opacity. The selected link stays at full opacity. Compositing the current theme colors at 82% gave a lowest contrast of 4.80:1 against the casing across the radio, neutral, and MQTT lines in both themes. That calculation covers the color pairing inside the stroke. The rendered map check covers the shape and backing over a fixture with variable map tiles. [W3C non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html)

## Fade by age

Age the directional evidence that determines the line. Use the report that supplies its width when SNR is available, and the report that established the hop otherwise. Read the observation timestamp and the server's freshness threshold for that link. A newer observation of the same direction can make the line brighter. A radio's general last-heard time can include traffic through other links. For a neighbor report, age the report itself. Its timestamp records when BunnyUI observed the report, and the underlying SNR may be older. The thresholds follow the [workspace evidence contract](../../architecture/unified-observation-model.md) and the reporting interval named by [Meshtastic Neighbor Info](https://meshtastic.org/docs/configuration/module/neighbor-info/).

| Evidence                            | Begin fading                          | Reach the readable floor           |
| ----------------------------------- | ------------------------------------- | ---------------------------------- |
| Direct or gateway reception         | 1 hour                                | 2 hours                            |
| Reported neighbor, interval known   | One reported interval plus 30 minutes | Two reported intervals plus 1 hour |
| Reported neighbor, interval unknown | 6½ hours                              | 13 hours                           |
| Traceroute hop, including MQTT      | 12 hours                              | 24 hours                           |

Use full opacity until halfway through the freshness window, then reduce it linearly to 72% at the existing stale threshold. For example, a neighbor reporting every four hours starts fading at four and a half hours and reaches the floor at nine hours. At that floor, the least contrasting of the measured theme pairings is 3.85:1 against the opaque casing. Leave the stroke at the floor while its evidence remains in the chosen time range. During packet playback, cap the stroke at the playback opacity and use the same floor. Width continues to represent signal throughout the fade.

Anchor age to the current view's cutoff. Reevaluate opacity once a minute in a live view. A paused or historical view uses its fixed cutoff. Use the existing time label to show recency, including an unknown timestamp. Preserve full contrast for active traces, pending requests, and forced colors.
