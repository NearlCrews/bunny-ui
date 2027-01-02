# Foundations

This document holds the values and words behind the [design principles](principles.md). [tokens.json](tokens.json) holds the sizes, type, layout, motion, and palette that all themes share, and each file in [themes](themes/index.json) holds the colors and shadows of one theme. They are project-specific dictionaries with explicit alias strings such as `{palette.neutral.100}`. It does not implement a third-party token format. No runtime dependency is required to read it.

## Color and emphasis

Components consume semantic roles under `color`, not palette primitives or inline color literals. The generator `scripts/themes.mjs` resolves aliases and writes the CSS variables of each theme. Run `npm run themes:generate` after a change of a value, and commit the files that it writes. A theme can replace a whole family of the shared palette, never single shades of one. Domain data stores semantic protocol/evidence/state values, never presentation colors.

| Role | Use |
| --- | --- |
| Canvas, inset, surface, raised | Workspace, recessed data areas, panels, and overlays. Avoid a card around every fact. |
| Primary and secondary text | Identifying content and supporting metadata. Unknown and stale values remain readable. |
| Subtle border | Decorative separation only. It must not be the sole cue defining a control. |
| Control border | Required control boundary, chart axis, or meaningful outline on a documented surface. |
| Action and selection | Jade identifies the primary action, focus, and selected objects. Add shape, border, and text state. |
| Attention | Amber, for something that needs a look. Always with a word, such as `Battery is low`. |
| Protocol | No color of its own. A circle marks Meshtastic, a diamond marks MeshCore, and the page of the radio says which one it is. |
| Radio 1 to 6 | The circle beside the messages of a radio, with its short name. The ID of the radio chooses the color, which has no meaning. Always with the name of the radio. |
| Own radio | White on a dark map and black on a light one, with its name. |
| Danger | Red for an error or destructive action, with an explicit label and icon. |
| Other status | Neutral text and distinct icons for success, pending, stale, and unknown. Do not use jade to say that something is healthy. |

Use one filled primary action on each screen; secondary actions have neutral surfaces. Do not turn every live value into a bright badge.

Solid text backgrounds are preferred. A translucent map control needs an opaque backing sufficient for contrast across every underlying tile. Declared solid-color contrast is measured in [contrast.md](contrast.md); map tiles, antialiasing, compositing, and focus on all actual states still need browser checks.

## Typography and values

The interface font is Overpass, served by BunnyUI itself, with the system font as the fallback. Never load a font from another host. The font definition corrects the height of the text, so that capitals stand in the middle of a button, a field, or a row. Do not move text with padding for that. The system font draws the middle dot and separate accents, because Overpass gives them no width in a browser. Identifiers use the code stack in the tokens. Use the weights 400, 600, and 700. Keep text below 18 pixels at weight 400 or greater.

| Role | Size at a 16px root | Line height | Use |
| --- | --- | --- | --- |
| Title | 28px, or 26px on a phone | 1.15 | The one heading at the top of the panel. |
| Row title | 18px | 1.25 | The name of a radio, a conversation, or a setting. |
| Body | 17px | 1.4 | Sentences, fields, and buttons. |
| Small | 15px | 1.3 | The second line of a row, ages, and values. |
| Marker | 14px | 1.2 | Names on the map. Nothing is smaller, except the 12px credit for the map data. |

Caption and compact code use the 14px minimum. The remaining changes to the type scale are listed under [token changes](#token-changes-with-the-new-layout).

Use rem sizes and unitless line heights. Wrapped descriptions of three or more lines use at least 1.4 line height. Headings descend in size and semantic level, using `-0.015em` tracking at 24px and larger. Keep prose near 65 characters per line. Inputs use at least 16px (`1rem`) on compact and coarse-pointer layouts so mobile browsers do not auto-zoom on focus. Use tabular figures for counters, timestamps, signal values, and numeric columns; align numbers at the trailing edge. Apply the monospace `code` stack to native node IDs, packet IDs, public-key fingerprints, regex matchers, and full DNS endpoints, wrapping mixed-direction identifiers in `<bdi>` with `overflow-wrap: anywhere` where needed.

Display SNR with its sign and dB unit, RSSI in dBm, a sample count, and the relevant window. A real zero stays zero; missing data reads `Unknown` or `Not observed` with a reason, never `0` or a plausible estimate. Relative ages expose an exact timestamp and timezone in focusable details. Range endpoints and aggregation intervals are explicit. Never truncate a copyable endpoint or identity without a way to reveal the complete value.

### Units

`Units` in Settings, `Appearance` offers `Match the region of this browser`, `Miles and Fahrenheit`, and `Kilometers and Celsius`. The first one is the default, and it follows the region of the browser's language. Some regions mix the two: a browser in British English shows miles, miles per hour, and degrees Celsius. This browser keeps the choice in the same way as the theme, and every open view and tab changes at once.

| Value | Kilometers and Celsius | Miles and Fahrenheit |
| --- | --- | --- |
| Long distance | km | mi |
| Short distance | m | ft |
| Wind | m/s | mph |
| Temperature | °C | °F |
| Rain | mm | in |
| Pressure | hPa | inHg |

- Stored values, requests, downloads, and the exact definition of a rule stay in metric units. `shared/units.ts` in the web application converts a value once, when it is shown.
- Radio values have one system: dB, dBm, MHz, volts, amperes, percent, and time. Light in lx and sunlight in W/m² do not change either.
- A limit in a rule is shown and typed in the chosen units, and its label names the unit. The stored limit changes only when a person types another number.
- Text that the server or a model writes keeps its units. An answer in Ask is written in metric units, so the facts and charts beside it are metric too, whatever the person chose. The facts that a person calculates without an answer follow the choice.
- A fixed distance in a sentence is rounded, such as `within about 12 miles` for 20 km.

## Space, shape, and icons

Use the named spacing scale. The primary rhythm is 4px; 2px is reserved for fine adjustments. Keep at least twice the within-group gap between groups. Default panel padding is 24px on wide screens and 16px on compact screens; grouped field gaps are 8px or 12px and section gaps are 24px or 32px.

Controls use an 8px radius; panels use 12px; dense data cells use 4px where needed. Round shapes are reserved for markers, status dots accompanied by labels, and compact chips. Use hairline borders and restrained shadows only for actual elevation. Do not introduce decorative gradients or persistent glows behind routine data.

Use one coherent outline icon family when implementation selects it. Default glyphs are 20px with consistent stroke weight; dense inline glyphs are 16px. Label unfamiliar actions. Icon-only actions require accessible verb-based names and a tooltip available on focus. Do not use a signal-bars icon as proof of remote control availability. The rabbit of the favicon is the logo in the header and on the sign-in page. The larger generated brand mark is a reference.

## Layout

The [principles](principles.md#12-works-for-everyone-on-every-screen) define one layout with two shapes. These are its values. The `layout` tokens hold them.

| Part | At least 768px wide | Below 768px |
| --- | --- | --- |
| Map | Fills the window | Fills the window above the sheet |
| Panel | 384px wide, 18px from the edges, as tall as its content, and scrolling inside. Use `Hide menu` to reveal the map and `Show menu` to restore the panel | A sheet at the bottom, 8px from the edges, with a half height of 56% and a full height that leaves 70px of the map. Use `Hide menu` to reveal the map and `Show menu` to restore the panel |
| Wide panel, for traffic, links, topology, rules, and storage | At most 760px | The full-height sheet |
| Main places | One row at the top of the panel, with a `Hide menu` button and a compact labeled `Alerts` indicator below it when alerts need a look or could not load | The same row at the top of the sheet |
| Map buttons | A group at the lower trailing corner with controls for zoom, grouping radios, the legend with the switches for lines, showing packets, and pausing live updates. A mesh with at most 25 radios has no group button | The same group above the sheet. While something is open in the sheet, a `Tools` button at the upper leading corner holds the group |
| Credit for the map data | Lower trailing corner | Directly above the sheet |

In a window less than 512px tall, the sheet takes the full height, and `Map` brings the map back. Text and panels grow with the text size of the browser; no height may cut off text.

Every field in a form shares one leading edge, one width, and one height of at least 44px. Only fields that belong together, such as a number and its unit, may share a line.

Size full-height layouts with `100dvh` rather than `100vh`, and never set `maximum-scale=1` or `user-scalable=no` in the viewport meta tag. BunnyUI does not set `viewport-fit=cover` either, so the browser keeps the page out of the area behind notches and rounded corners by itself. A change that sets it must add `env(safe-area-inset-*)` to every edge. Test at 320px, 390px, 768px, 1024px, 1440px, and 1920px, at 200% text size, and at the equivalent of 400% zoom on a 1280px window. A map or a wide table may keep its own labeled scrolling region, with a list as the alternative.

Use logical inline/block properties and DOM order matching reading order. Give text-bearing flex children a zero minimum inline size and grids `minmax(0, 1fr)` where they must shrink. Long node names, IPv6 addresses, translated labels, and private tailnet FQDNs must not push actions out of reach. Account for safe areas and the mobile keyboard.

## Motion, layers, and live updates

Use 100ms for immediate control feedback, 160ms for panel transitions, and at most 240ms for ordinary movement. Movement is enabled only when reduced motion is not requested. Under reduced motion, use instant changes or brief opacity transitions. Do not animate graph layout indefinitely or pulse every received packet.

Use the shared layer scale: canvas, map overlays, chrome, inspector, popover, modal, and notifications. Portaled menus follow their trigger's accessible relationship. Modal dialogs make the background inert, contain focus, close on Escape where safe, and restore focus to the trigger. A nonmodal inspector does not trap focus.

Live updates need a visible pause control. Pausing freezes the presented dataset and its time label, not collection. Preserve focused rows and explicit sort order while new data arrives; offer `Show new observations` instead of moving content under a pointer. Coalesce background status announcements and announce meaningful user-triggered outcomes, not every packet.

## Freshness

Every view uses three states: `Recent`, `Stale`, and `Never observed`. The API returns the state and its threshold. The thresholds can be changed in Settings > Display.

| Evidence | Stale after | Basis |
| --- | --- | --- |
| Node last heard | 2 hours | The same period that Meshtastic firmware uses to count a node as online |
| Neighbor report | 13 hours, or twice the reporter's declared interval plus 1 hour | Two reports at the 6-hour default |
| Traceroute | 24 hours | Working default |
| Telemetry | Twice the expected interval, or 2 hours when unknown | Working default |

A disconnected source is shown separately. It does not make evidence stale sooner.

## Words

The interface uses plain words. The API, the code, and the technical documents keep the exact terms below, which also appear in advanced sections.

| In the interface | Technical term | Do not show on a first screen |
| --- | --- | --- |
| Radio | Node | Node, device, station |
| Your radio | Source radio | Managed node, local node |
| Connection | Source | Source, feed, collector |
| How it connects: USB cable, Bluetooth, Wi-Fi, or MQTT | Serial, Bluetooth, TCP, or MQTT | Transport, serial port, broker |
| Heard directly, or through another radio | Reception, hops, and evidence type | Reception, hop count, evidence |
| Strong, or weak | SNR and RSSI | A number without its unit |
| Alert | Rule that notifies | Rule, trigger, condition |
| Watch | Watched | Favorite, managed |
| The name of the channel, such as LongFast (primary channel) | Primary channel | Everyone nearby, channel index, broadcast |
| Mesh group | Logical network | Network, mesh of BunnyUI |
| Channel password | Channel key, PSK | Key without a noun |
| API key | Access key | Key without a noun |
| Public key | Identity key | Key without a noun |
| Traceroute | Traceroute | Trace the route, traced route |
| Remote requests | Diagnostics, commands | Requests |
| Previous IDs | Linked identities | Other IDs |
| Public MQTT server, or custom MQTT server | Source of the type MQTT | Internet, server by hand |
| Airtime limit | Transmission budget | Budget, sending time |
| Phone app | Virtual node | Virtual node, endpoint |
| Ask | Mesh analysis | Model, tool, token |
| Needs a look | Attention | Warning, degraded |

For a thing that belongs to Meshtastic or MeshCore, use the word of its app or its documents: traceroute, primary channel, direct message, companion radio, repeater, OK to MQTT. A word that BunnyUI invents is only for something that exists only in BunnyUI, and its hint says so: `A group exists only in BunnyUI`. `Owner`

These words are `Project` choices, and the [test with people](principles.md#test-with-people) checks them.

### Values that look the same everywhere

- An address with a port is always `host:port`, such as `192.0.2.10:4403`. The Android app of Meshtastic has two fields, so the page of the phone app says so. `Owner`
- A date with a time is in the time zone of the browser, and names it: `2026-12-28 15:23:00 EST`. A field for a time says the zone in its label. The API, exports, and logs keep UTC. `Owner`
- A field for a radio, a port, or a time zone offers the known ones while the person types, in the list of BunnyUI (`ui/Suggest.svelte`) and not in the one of the browser, which stays open on some phones. A field for any ID accepts other valid values, and a field for a known radio (`ui/RadioField.svelte`) asks for one from the list. Below the field stands the name that belongs to an ID, or that BunnyUI has not heard it yet. `Owner`
- An ID that only BunnyUI uses never appears in a field or in a list. A name that two radios share gets the ID behind it.


### Technical terms

Use one term for each thing in the API, the code, and technical documents.

| Use | Meaning | Do not use |
| --- | --- | --- |
| Source | A configured radio, TCP endpoint, MQTT subscription, or MeshCore interface | Feed, ingest path, collector |
| Source radio | A connected physical or remote-TCP radio owned by a BunnyUI source | Managed node, local node |
| Gateway | A node that uploads what it hears to MQTT | Source |
| Connection | How a source attaches: Serial, Bluetooth, TCP, or MQTT | Transport, as a label for RF |
| Packet | One logical packet after deduplication | Unique packet |
| Reception | One source's or gateway's record of a packet | Observation, as a count label |
| Heard by | The sources or gateways that received something | Observed through, received through |
| Watched | The user's marking on a node | Favorite, managed |
| Command radio | The connected radio that sends commands to nodes heard only over MQTT | Mesh identity, bot, virtual sender |
| Virtual node | The endpoint that Meshtastic apps connect to | Mobile app access |

Every error names what failed and the next action. A single word such as `Error` or `Unavailable` is not enough.

## Themes

BunnyUI has a dark and a light theme, by decision of the owner. More themes can follow. A theme is one file with a value for every role under `color` and `shadow`, and one line in the [theme list](themes/index.json). Everything else, such as sizes, type, and layout, is shared by all themes. A component names a role and never a color or a theme, so a new theme changes no component. The plan for the rebuild describes the files, the generator, and the switch.

- A color keeps its meaning in every theme: jade for actions and selection, amber for what needs a look, and red for danger.
- Each theme has its own contrast checks for every listed pair. A theme that fails one is not offered.
- The attention marker is amber with an exclamation mark in both themes. In the light theme it also has a dark amber ring, because amber alone is too pale on a light map.
- The map has natural colors in both themes: blue water, green parks, and warm gray land and roads. The owner chose them from ten schemes on December 27, 2026, because the radios, their names, and the map had almost one color before.
- The color of a line says whose it is: jade for the person's own radios, a second jade for the opened one, and blue for the others. Orange is only for a traceroute in progress, and red for one without an answer. The pattern also differs, because color never says it alone. Dots mean MQTT and take the color of the line's owner. [Map link visibility](../features/link-visibility.md#whose-line-it-is) has the rules.
- Radios, their groups, and the selection use a brighter jade than the buttons. A fine border separates the name of a radio from the land.

### Light theme

The values are in [light.json](themes/light.json). It keeps the three hues of the dark theme. The lowest contrast of each pair, including on land, green areas, and water, is on the page of [measured contrast](contrast.md).

- White is the page, the panel, and the field. A pale green gray raises a surface, and a deeper one marks hover and the current place.
- A mark on the map and a border of a control are dark enough for water, the darkest part of the light map.
- Signal steps go from middle blue to dark blue, so a stronger signal stands out more. In the dark theme, they go from middle blue to pale blue.

## Token changes with the new layout

The token files drive the running application, so some values change together with the screens. The attention color, the map colors, the font, and the [layout](#layout) are in place. These changes follow:

| Token | Change |
| --- | --- |
| `typography.role` | The sizes in [typography](#typography-and-values) |
