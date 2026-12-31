# Map link visibility

The color and pattern of a link show whose it is, its width shows signal strength, its opacity shows its age, and its time label shows when it was observed. Round dots show a link over MQTT. The [map principles](../system/principles.md#6-a-map-that-explains-itself) describe the link details available in the existing panel.

## Whose line it is

The two ends of a line decide its owner. The radio that reported it does not.

| Owner  | Meaning                                                                                                                        | Color            | Radio line                           |
| ------ | ------------------------------------------------------------------------------------------------------------------------------ | ---------------- | ------------------------------------ |
| Own    | At least one end is a radio of the person's own, which is set up as a direct source. It stays own while that source is offline | `map.line`       | Solid                                |
| Opened | Not own, and one end is the radio that the person opened                                                                       | `map.lineOpened` | Long dashes, 20 px and 7 px between  |
| Other  | Every other line                                                                                                               | `map.lineOther`  | Short dashes, 10 px and 6 px between |

Opening one of the person's own radios changes no color. An opened radio keeps its lines while one of them is selected. A dash has the same length on the screen at every width, so a strong line does not look like a line of another owner. A link over MQTT has round dots in the color of its owner.

Only a traceroute that waits or plays has `map.lineTrace`. A hop that arrived, and a saved one, has the color of its owner, with dots over MQTT. A hop by radio stays solid here, because its arrow already sets it apart from a saved line. A request without an answer has `map.lineLost` and a cross, also when the radio refused it or it expired. In forced colors every line is `CanvasText`. The patterns stay, and the markers and the line's details name the owner of an MQTT link.

## Contrast and strength

| Evidence or signal                            | Base map line                               |
| --------------------------------------------- | ------------------------------------------- |
| Strong radio signal, at least 0 dB SNR        | 5 px                                        |
| Middle radio signal, -15 dB to below 0 dB SNR | 3.75 px                                     |
| Weak radio signal, below -15 dB SNR           | 2.5 px                                      |
| Reported RF link with no measured SNR         | 3 px, and the details say that it is unknown |
| MQTT hop                                      | Dots, 3.8 px at neighborhood zoom           |

The combined map line uses the weaker of the latest available directional signals. Its details state which direction the measurement describes. A traced route uses each reported hop's own SNR as it plays and once it settles. The route's zoom-dependent base adjusts all its widths. A pending request and a hop through an unnamed radio use the existing broken pattern. [Meshtastic traceroute](https://meshtastic.org/docs/configuration/module/traceroute/)

A settled MQTT link uses 65% of its calculated stroke width at zoom 9.3 and below, 75% at zoom 10.15, and full width at zoom 10.86 and above, so its smallest dots of 2.5 px still show a color. The map interpolates between those sizes, and its casing shrinks by the same factor. Active traceroute playback uses the standard route widths for both transports.

The casing adds 2 px on either side of a full-width stroke and stays opaque in both themes. It is solid under a dashed line, so the line still reads as one. Packet playback can reduce the main stroke of a radio line to 82% opacity. The selected link and MQTT dots stay at full opacity. Compositing the current theme colors at 82% gave a lowest contrast of 4.52:1 against the casing across the three owner colors in both themes. That calculation covers the color pairing inside the stroke. The rendered map check covers the shape and backing over a fixture with variable map tiles. [W3C non-text contrast](https://www.w3.org/WAI/WCAG22/Understanding/non-text-contrast.html)

## Fade by age

Age the directional evidence that determines the line. Use the report that supplies its width when SNR is available, and the report that established the hop otherwise. Read the observation timestamp and the server's freshness threshold for that link. A newer observation of the same direction can make the line brighter. A radio's general last-heard time can include traffic through other links. For a neighbor report, age the report itself. Its timestamp records when BunnyUI observed the report, and the underlying SNR may be older. The thresholds follow the [workspace evidence contract](../../architecture/unified-observation-model.md) and the reporting interval named by [Meshtastic Neighbor Info](https://meshtastic.org/docs/configuration/module/neighbor-info/).

| Evidence                            | Begin fading                          | Reach the readable floor           |
| ----------------------------------- | ------------------------------------- | ---------------------------------- |
| Direct or gateway reception         | 1 hour                                | 2 hours                            |
| Reported neighbor, interval known   | One reported interval plus 30 minutes | Two reported intervals plus 1 hour |
| Reported neighbor, interval unknown | 6½ hours                              | 13 hours                           |
| Traceroute hop by radio             | 12 hours                              | 24 hours                           |

Use full opacity until halfway through the freshness window, then reduce it linearly to 72% at the existing stale threshold. For example, a neighbor reporting every four hours starts fading at four and a half hours and reaches the floor at nine hours. At that floor, the least contrasting of the measured theme pairings is 3.65:1 against the opaque casing. Leave the stroke at the floor while its evidence remains in the chosen time range. During packet playback, cap the stroke at the playback opacity and use the same floor. Width continues to represent signal throughout the fade.

Anchor age to the current view's cutoff. Reevaluate opacity once a minute in a live view. A paused or historical view uses its fixed cutoff. Use the existing time label to show recency, including an unknown timestamp. Preserve full contrast for active traces and forced colors. A pending request reaches full contrast once in 2.8 seconds and drops to a third in between, because the pulse says that BunnyUI still waits. The panel says the same in words, and the pulse stops with `Pause live updates` or less motion. MQTT dots never fade, because color is their only sign of the owner. Their time label shows their age.
