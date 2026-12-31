# Packet view

Status: approved by the owner on December 26, 2026, with the view off at first, and built on the same day. The record has the evidence, the measurements, and the known limits. Mockups 32 to 35 on the [review page](../2026-12-26-simple-first/review.html) show it with real movement, in both themes and in two sizes.

The question that it answers: **what is happening on my mesh right now?** One button on the map turns it on. Then each notable packet travels over the map while a short note says what it is. A traced route travels out to a radio, and comes back when the answer arrives.

## What a person sees

- **The button** is the map button above pause, `Show packets`. It is off at first, and the browser remembers the choice. Requests that your rules send and their answers still appear while it is off.
- **A packet** is a dot with a tail. A ring spreads from the radio that sent it, and a smaller ring shows where it was heard. The lines between radios step back while the view is on.
- **The note** at the top of the map says what moves: `Sam's truck sent a message`, and below it `Heard directly`. Pressing it opens `Latest packets`. While `Show packets` is off, the note appears only while a rule's request or answer is drawn.
- **Latest packets** lists the last 20 in words, with their times. It holds the same information without movement, so nobody needs to watch the map.
- When the view is on and nothing has happened yet, the note says `Waiting for the next packet`. On a quiet mesh, nothing is invented to fill the time.

## What is notable

| Shown                                                               | Reason                                                       |
| ------------------------------------------------------------------- | ------------------------------------------------------------ |
| A message, to everyone or to one radio                              | People talk. The view shows who and when, never the text     |
| A traced route, by the person or by another radio                   | It is the only packet that tells which way it went           |
| A radio heard for the first time, or again after 6 hours of silence | The mesh changed. The 6 hours are those of the default alert |
| A request that BunnyUI sent for a person or a rule, and its answer  | The person sees what their own radio does                    |

Positions, battery reports, names, neighbor reports, confirmations, copies, and replays are not shown. They are most of the traffic, they repeat by themselves, and they would hide the rest. `Show all traffic` leads to the [Traffic view](unified-workspace.md), which has them all.

There is no setting for this list. If the test with people shows that something is missing or too much, the list changes for everyone.

## Sending a traceroute

The page of a radio gets `Send traceroute over radio`, or `Send traceroute over MQTT` if the server reaches the radio only that way. The action opens a review of the sending radio and channel. Only `Send traceroute` in that review queues a request.

| Moment                                                        | On the map                                                                                                                                                                              | In the panel                                                                              |
| ------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------- |
| Sent                                                          | Rings spread from the person's radio, and a dotted straight line in the traceroute color, with a question mark, points to the other one. It fades slowly out and in while BunnyUI waits | `Asking Boathouse for the route. This can take a minute.`                                 |
| The answer arrives                                            | The packet travels out, one hop after another, and then back. Each hop then fades from the traceroute color to the color of its owner. Lines with arrows remain                         | `There: Cadillac Summit, then Echo Lake` and `Back: Eagle Lake`                           |
| No answer, or a request that failed after BunnyUI accepted it | The dotted line fades to red, and a cross replaces the question mark                                                                                                                    | `Boathouse did not answer. BunnyUI cannot tell how far the request got.`                  |
| The answer arrived, but BunnyUI could not read it             | The dotted line fades to the color of its owner, and keeps the question mark                                                                                                            | `Boathouse answered, but BunnyUI could not read the route.` `Load it again` sends nothing |

**The way out is known only when the answer arrives.** The radios on the way write themselves into the packet, and the first news of them is the reply. So BunnyUI does not show the packet hopping while it waits, because it would be a guess. When the answer is there, the map plays what was reported.

The result shows the signal of each hop below its direction, as the radio at the end of the hop received it, or says that it is unknown. `Hop evidence` identifies the receiver and gives the observation time and source when available. A reported relay uses its known display name or its native `!xxxxxxxx` ID. A hop without a reported ID remains unknown. The distinction follows [Meshtastic's traceroute documentation](https://meshtastic.org/docs/configuration/module/traceroute/#relaying-nodes). If a radio of the route has no place on the map, the result names it, or says how many are missing. A dashed line joins the radios on both sides of the gap, so the route never breaks off between its ends. The line has a label with the name of the missing radio, or with their number, such as `2 radios`. A bare number would look like a group of radios. A direction that starts or ends at a radio without a place stays open there, and the result says that not all of it is drawn. `Compare routes` opens saved replies without sending a request.

A person who traces a route sees it move even when the packet view is off, because they asked for it. Traceroute requests, playback, and the open route stay visible under any combination of the Radio lines and MQTT lines switches. Ordinary packets and background links follow those switches. The map moves only if a part of the route would be out of sight. The existing limits for sending stay as they are, and tracing again is never automatic.

Traced routes and pending request lines widen as the map zooms out. The
adaptive base is 3.75 pixels at neighborhood zoom, 5.2 at town zoom, and 7.2
at region zoom. [Map link visibility](link-visibility.md) describes how
reported signal changes each stroke and how the backing keeps it legible.

## Only what is known

A radio transmission spreads in all directions, and most packets do not say which radios passed them on. Each packet therefore gets one of these forms:

| What the records say                          | What moves                                                                                                                                                                                                                                                                                                                                |
| --------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Heard directly, without a hop                 | A solid path from the sender to the radio that heard it                                                                                                                                                                                                                                                                                   |
| Heard after some hops                         | A dotted path with a question mark, and `Through 2 unknown radios`                                                                                                                                                                                                                                                                        |
| Heard, without a sign of how                  | A dotted path with a question mark, and `May have come through other radios`                                                                                                                                                                                                                                                              |
| A traced route                                | Hops in their order, each with an arrow. A hop has the traceroute color while it plays. On the page of the radio that was asked it then stays in the color of its owner, and elsewhere it disappears. A hop by radio is solid, a hop over MQTT is a row of round dots, and a hop that did not name itself is dotted, with a question mark |
| The list of a traced route                    | Each hop starts with a small sample of its line, with a question mark beside a radio without a name. The words say `over MQTT` or the signal. A direction without any reading has one line, `Signal unknown`, with a sample of each kind of line in it                                                                                    |
| Heard by several radios                       | One path to each of them, at the same time                                                                                                                                                                                                                                                                                                |
| Received over MQTT                            | The note says `Over MQTT`. Only a reported direct reception by a gateway gets a path                                                                                                                                                                                                                                                      |
| A traced route past radios without a position | A dashed line with their name or their number, from the last radio with a place to the next one. It has no signal, because it is not one hop                                                                                                                                                                                              |
| The sender or the receiver has no position    | No path. The note and the list still name the packet, with `No position`                                                                                                                                                                                                                                                                  |
| Sent by the person's own radio                | Rings only, until another radio reports it                                                                                                                                                                                                                                                                                                |
| A request of BunnyUI, also from a rule        | Rings and a dotted straight line to the radio that was asked, until the answer arrives or for a minute. Rule requests and answers also appear with the view off                                                                                                                                                                           |
| Inside a group on the map                     | The path starts or ends at the group                                                                                                                                                                                                                                                                                                      |

- The speed shows the order of events and not the speed of radio. Every hop takes the same time, whatever its length.
- Shape carries the meaning of a path: a full dot for a known one, and a hollow one with a question mark for an unknown one.
- A moving packet has the color of the person's own lines on a hop that touches their radio, and the color of other lines elsewhere, also over MQTT. A traceroute has its own color until its hops arrive. A request of another kind has the color of own lines.
- Rings have the traceroute color for a traceroute. Otherwise they have the color of own lines when the person's radio sends, and that of other lines when another one does.
- MeshCore packets follow the same table, with the links that BunnyUI already accepts for them. BunnyUI only observes MeshCore, so it traces no routes there.

## Movement without a burden

- **Off** leaves rule requests and their answers visible when they happen, and the other map lines stay at full strength. `Pause live updates` stops all packet playback, and a waiting traceroute stays still. Packets from a pause are in the list and are not played later.
- **Less motion.** If the device asks for less motion, nothing travels. The path appears as a whole, stays for a moment, and disappears. A waiting traceroute keeps its full strength, and its result shows at once.
- **Limits.** At most three packets move at once, and at most five wait. Packets that arrive together start one second apart, so each note can be read. When more arrive, the note counts them: `4 more messages`. No more than two rings start in one second at the same place, which stays below the limit for flashes. A waiting traceroute fades out and in once in 2.8 seconds and never disappears. A packet that is older than 30 seconds goes only into the list.
- **A hidden page** draws nothing and catches up only in the list.
- **Screen readers** get the list. The note is not announced for each packet, because a busy mesh would never stop talking. The result of a trace is announced once.
- **Nothing is sent.** The view only reads what BunnyUI has already recorded. Only the button for tracing uses the air.

## How it is built

**Server.** The live stream only says that something changed, and the workspace returns links without the order of their hops. One read, `GET /api/v1/workspace/movements`, returns the latest notable packets after a cursor, at most 50 at once and none older than 15 minutes: the kind, the time, the sender, the receivers, the hops in their order, the number of unknown hops, and the evidence for each hop. It uses the rules in `storage/evidence.py` that already decide what counts as a link, so the two can never disagree. It needs no new table. One migration adds an index for the senders of MeshCore packets, so that a radio which returns after a silence is found quickly. It requires `observe:read`, as Traffic does, and it returns no text and no position. A rule's dispatch tells browsers to read a fresh snapshot. The snapshot carries only the time of the latest rule request from the past two minutes that the movement feed can show.

**Application.** The map loads the packet feed and drawing layer when the view is turned on or the snapshot names a recent rule request. With the view off and no recent rule request, the map makes no extra request and loads no packet scripts. The drawing layer sits above the map and stops completely when nothing moves. The list and the route on the page of a radio load on their own when a person opens them.

**Known limit.** Newer Meshtastic packets carry one byte of the radio that passed them on last. BunnyUI does not record it today. With it, the last hop could often be named. That changes what is recorded, so it is a separate decision and not part of this design.

## Place in the plan

The packet view is the last part of stage 3, Map, because it needs the new map, the page of a radio, the groups, and the pause button. It is committed on its own, so the stage does not wait for it.

The acceptance matrix holds these requirements as rows 22 to 24:

| Requirement                                                                                                                                                              | Evidence                                                                             |
| ------------------------------------------------------------------------------------------------------------------------------------------------------------------------ | ------------------------------------------------------------------------------------ |
| Every path on the map has a record behind it, unknown hops are shown as unknown, and a route is played only after its answer                                             | Tests that compare the drawn paths with the records, for each row of the table above |
| With the view on, 5,000 radios, and 20 notable packets in a second, the map keeps its measured limits. With the view off, it costs nothing without a recent rule request | The scale measurement, and a test that no request is made                            |
| Off, pause, less motion, a hidden page, and the list work                                                                                                                | Browser tests in both themes and in two sizes                                        |

## Changes to the rules

The approval changed these rules of the [design principles](../system/principles.md):

| Earlier rule                                                                                     | New rule                                                       | Reason                                                              |
| ------------------------------------------------------------------------------------------------ | -------------------------------------------------------------- | ------------------------------------------------------------------- |
| Movement is short, never repeated for each packet, and gone when the device asks for less motion | The same, except in the packet view, which the person turns on | The rule protects people from movement that they did not ask for    |
| Nothing permanent covers the map except the panel, the map buttons, and the credit               | The note of the packet view may, while the view is on          | It says what moves                                                  |
| The map buttons are zoom in, zoom out, and pause                                                 | `Show packets` stands before pause                             | One press on, and one press off                                     |
| Defaults                                                                                         | `Packets on the map`: off                                      | A map that moves by itself distracts, and a phone needs its battery |

The owner added an exception for requests from your rules and their answers. The map reuses the existing note and the list. The note is temporary with `Show packets` off, and the pause button and less-motion preference govern the exception too. See [A map that explains itself](../system/principles.md#6-a-map-that-explains-itself), [Interrupt rarely](../system/principles.md#10-interrupt-rarely), and [Works for everyone, on every screen](../system/principles.md#12-works-for-everyone-on-every-screen).

## Sources

Opened on December 26, 2026.

- [MeshMonitor, maps](https://meshmonitor.org/features/maps): its live packet layer is "off by default" and "never transmits on the mesh". A dashed line means that "the last relay is not known".
- [Colorado Mesh Client, live traffic map](https://colorado-mesh.github.io/mesh-client/live-traffic-map/): "Animation shows observation order, not radio propagation speed. Missing positions and unknown hops leave gaps."
- [Meshtastic, traceroute module](https://meshtastic.org/docs/configuration/module/traceroute/): Meshtastic "does not keep track of the nodes a message used to hop to the destination", and a trace is to be used "as a diagnostic, not as a monitor".
- [WCAG 2.3.1, three flashes or below threshold](https://www.w3.org/WAI/WCAG22/Understanding/three-flashes-or-below-threshold.html): nothing "flashes more than three times in any one second period".
- [WCAG 2.2.2, pause, stop, hide](https://www.w3.org/WAI/WCAG22/Understanding/pause-stop-hide.html), for the button and the pause.
- [Apple, motion](https://developer.apple.com/design/human-interface-guidelines/motion): "Make motion optional".
