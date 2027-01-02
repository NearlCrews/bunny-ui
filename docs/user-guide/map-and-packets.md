# Read the map and follow packets

Open **Map** to see radios with reported positions. Select a marker for the last time BunnyUI heard it, its battery when reported, and how it was heard. Use **Watch** if you want that radio included in the default watch alerts. Use **Show all** under **Radios** to search the full **All radios** list, including radios without a reported position.

On a phone, tapping a radio opens its details and centers it in the visible map above the sheet. Tap open map space to collapse the sheet. The menu button brings back the same page, including any edits. On a wider screen, clicking open map space clears a selected radio or link. Right-click the map, touch and hold it, or focus it and press Enter, for **Center here** and **Show all radios**. To place a radio, open its **Place on the map** page, then click or tap where it belongs.

Use **Hide menu** at the top of the panel to see more of the map. Use the menu icon in the upper corner to restore the page you were on. Selecting a radio or link opens the panel again. When you inspect a radio or link, or expand the sheet, open **Tools** for zoom, the legend, and playback. Tap the map credit button to read the map sources. When alerts need a look, the **Alerts** shortcut shows how many and opens the list directly.

A **Public key needs review** alert names the radio. **Open radio** takes you to its **Public key** page. Compare the keys with the one the radio's owner sees in their app before choosing which to trust.

## Find out what a line means

Select a line to see the two radios and the evidence behind it. A local reception records which receiver heard the packet. A neighbor report describes a link as one radio reported it. Check the direction, report time, and signal before drawing a conclusion about how the radios can hear each other.

Open **Map legend** in the map toolbar to see what each line looks like:

- A solid green line belongs to one of your own radios. These are the radios you connected to BunnyUI.
- Long dashes in another green belong to a radio you open. They stay while you look at one of its lines.
- Short blue dashes are lines between other radios.
- Round dots are a hop over MQTT, in the color of the radio they belong to.
- An orange line is a traceroute in progress. It fades slowly out and in while BunnyUI waits. When the answer arrives, each hop gets an arrow and the color of its owner. A red line with a cross means that no answer came.

A line between your radio and any other one always counts as yours. **Graph legend** explains the lines under **Topology**. There, a broken line is a neighbor report, a route hop, or a guess. The graph shows who hears whom by radio, so it leaves out hops over MQTT.

![A graph of a large fictional mesh, with the connections of Hilltop Base and Lake Station in green](media/topology.webp)

Thicker radio lines show a stronger reported signal. For a link with measurements in both directions, the map uses the weaker of the two latest directional readings. Select a line for its summary and observation time. Open **Advanced connection details** for signal readings in dB. When no signal was reported, the summary says that it is unknown. Zoom out and the dotted lines get thinner, with an outline to keep them legible.

Older radio links fade after half their freshness window. Direct links start fading after one hour and reach their faintest at two hours. Traceroute hops fade from 12 to 24 hours. Neighbor reports use the reporting interval when it is available and fade from 6½ to 13 hours otherwise. Dots do not fade. Open a line to see it at full contrast and to read its age.

Open **Filters and time** to change the radios or time period. These filters also apply to the lists of radios and links and to **Traffic**.

## Choose which lines to show

To find your own radios again after you moved the map, open **Map legend** and select **Center on my radios**.

Open **Map legend** and turn on **All known connections** to see the lines between other radios too. They cover the time period and filters you chose. Turn it off to see only the lines of your own radios, the radio you open, and reports you asked for. Until you use the switch, a map of up to 25 lines shows all of them, and a larger one shows only the near ones. **Graph legend** has the same switch, and there the limit is 500 lines. BunnyUI draws at most 5,000 lines, with yours first.

Switch **Radio lines** and **MQTT lines** on or off independently. The choices apply to network links and ordinary packet paths. Radio markers and traceroute playback stay visible with both switches off. A route you opened stays on the map after its animation while you inspect it. BunnyUI remembers your choices in this browser. Select **Reset** to return to the first settings. Move your pointer over a toolbar button or focus it with the keyboard for a short description.

![The Map legend on a fictional map, with a sample of each line, the switches for the lines to show, and the button that centers on your radios](media/traffic-controls.webp)

## Watch recent packets

Use **Show packets** in the map controls, just above **Pause live updates**. A short note describes the packet as it moves. Select the note to open **Latest packets**, which lists recent notable traffic with its times. For a longer view, open **Traffic** under **Settings → Advanced: expert views, rules, and sharing**. **Pause live updates** holds the map in place. BunnyUI follows your device's reduced-motion setting and shows the whole reported path together.

The animation shows the order of observations and hops. A solid path shows a reported radio hop. Round dots show a hop over MQTT. A path that touches your radio has the color of your own lines, and any other path has the color of other radios. A dotted path with a question mark indicates unnamed relays. When BunnyUI cannot tell which transport a path used, the path appears with both switches on. Open the packet or radio details to read that evidence as text.

<details>
<summary>Show the packet animation</summary>

![Messages spread from radio to radio on a fictional map, and a rule traces a route to Lake Station](media/live-packets.gif)

</details>

## Trace a route

1. Open the destination radio on the map. Choose **Send traceroute over radio** or **Send traceroute over MQTT** to review the sending radio and channel. Confirm with **Send traceroute**. This uses airtime.
2. While BunnyUI waits for an answer, a dotted orange line with a question mark points to the radio you asked. The line fades slowly out and in. If no answer comes, it turns red, and a cross replaces the question mark. When a reply includes a route, **There** and **Back** list the directions and any available signal readings. A reading can be negative, as in the example below. **Signal unknown** means no measurement was reported for that hop. Radios write 0 dB for a hop over MQTT, so BunnyUI shows such a hop as **over MQTT**. In rare cases, this was a real radio signal of 0 dB. Open **Hop evidence** for the receiver, observation time, and connection that provided each direction. A relay without a display name appears by its `!xxxxxxxx` ID, which you can search for in **All radios**. A hop that did not report an ID appears as unknown, with a question mark on its line. On the map, each hop plays in orange and then takes the color of its owner: green for a hop that touches your radio, a second green for the radio you opened, and blue for the others. If a radio on the way has no position, a dashed line passes over the gap to the next radio on the map. Its label names the missing radio, or says how many are missing. The line shows the order of the route, and not where those radios are. If the first or the last radio has no position, the route ends at the nearest one that does. The route lines grow thicker as you zoom out.
3. Use **Show it again** to replay the saved route, **Send it again** to review a new request, or **More about this radio → Compare routes** to compare saved replies. Comparing and replaying use only records BunnyUI already has.

Choose a Meshtastic channel the destination radio shares. The channel is part of the request whether it travels by radio or through MQTT. It leaves your radio's LoRa frequency and modem preset as configured. An MQTT path also needs gateways that forward the chosen channel. [Meshtastic channel settings](https://meshtastic.org/docs/configuration/radio/channels/) · [MQTT channel forwarding](https://meshtastic.org/docs/software/integrations/mqtt/)

![A traceroute from Hilltop Base to Lake Station. The panel lists the outbound and return hops and labels the MQTT hop.](media/packet-movement.webp)

The route from Hilltop Base passes through Pine Ridge and Mill Relay. The final hop to Lake Station uses MQTT and appears as dots. The panel lists the return path through Creek Gate.

<details>
<summary>Show the traceroute animation</summary>

![The fictional traceroute follows radio hops and a dotted MQTT hop across the BunnyUI map](media/packet-movement.gif)

</details>

## Choose a channel for a remote request

Open a radio, expand **More about this radio**, and select **Remote requests**. Pick a diagnostic under **Ask this radio for**. If several radios can send, choose one under **Send it with**. When the sending radio offers more than one channel, **Channel** starts with the last accepted request's channel for that radio in this browser. BunnyUI uses the lowest available channel number when it has no matching saved choice.

Select **Ask**, check the sending radio and channel in the review, and select **Send the request**. Follow its progress in **Earlier requests**.

When **Remote requests** receives the answer, the map shows the reporting radio's links to the neighbors it named, even with **Radio lines** off. These links start fading at 12 hours and reach their faintest at 24 hours, measured from the link observation. Use **Show reported connections on the map** to focus on them. You can also open **Reported connections** under **More about this radio**. A neighbor without a position stays on the list. The map draws links that match the workspace filters and have a position at both ends.

[Back to the user guide](README.md) · [Packet view reference](../design/features/packet-view.md) · [Manual requests reference](../../backend/COMMANDS.md)
