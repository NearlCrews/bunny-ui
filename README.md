# BunnyUI

BunnyUI is a self-hosted map, message center, and activity dashboard for Meshtastic and MeshCore. See which radios were heard, follow the path of a packet, talk to your mesh, and check the evidence behind each link.

[Run it with Docker](#run-bunnyui) · [Read the user guide](docs/user-guide/README.md)

![A traceroute moves across a fictional map. It goes from Hilltop Base through Pine Ridge and Mill Relay, follows a dotted MQTT hop to Lake Station, and returns through Creek Gate, while the panel lists the signal of each hop.](docs/user-guide/media/packet-movement.gif)

## Run BunnyUI

You need a 64-bit Linux computer, Git, [Docker Engine 26 or later, and the Compose plugin](https://docs.docker.com/engine/install/). A Meshtastic radio needs version 2.8 or newer. BunnyUI should work on a 64-bit Raspberry Pi 4 or 5 with 4 GB of memory. It has not been tested on one yet, so [tell us how it went](https://github.com/NearlCrews/bunny-ui/issues).

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git
cd bunny-ui
./deploy/compose.sh up
```

The last command downloads the newest release, starts it, and prints a link. Then:

1. Plug your radio into that computer, or turn on its Wi-Fi in the Meshtastic app.
2. Open the link on that computer, and create your account. No screen there? [Set it up from your phone](docs/user-guide/quick-start.md#start-on-a-computer-without-a-screen).
3. BunnyUI shows the radios that it finds. Select **Connect** beside yours, and then **See my mesh**.

Is your radio on Bluetooth? Run `./deploy/compose.sh up --bluetooth`. No radio yet? Choose **Public MQTT server** to see the Meshtastic mesh in your area.

| To | Run |
| --- | --- |
| Stop, and keep your data | `./deploy/compose.sh down` |
| Update | `./deploy/compose.sh update` |
| Back up the database | `./deploy/compose.sh backup` |

The [quick start](docs/user-guide/quick-start.md) has each step with pictures, and explains how to open BunnyUI from another computer.

## See your mesh at work

The mesh in these pictures is fictional.

**Watch packets cross the map.** Turn on **Show packets** to see who sent a message and which radios heard it. Dots mark a hop over MQTT. [Read how to follow packets and routes](docs/user-guide/map-and-packets.md)

![Messages spread from radio to radio on a light map, and a rule traces a route to Lake Station](docs/user-guide/media/live-packets.gif)

**Talk to your mesh.** Follow a conversation with its replies and reactions, search what was said, and see whether your message was sent or delivered. Each message you receive shows its hops and its signal. [Read how to use messages](docs/user-guide/messages-and-rules.md)

![The conversation list and an open channel beside the map, with quoted replies, reactions, and a sent message](docs/user-guide/media/messages.webp)

**See who hears whom.** The topology draws the mesh as a graph, with or without positions. Your own radios and the one you open stand out.

![A graph of a large fictional mesh, with the connections of Hilltop Base and Lake Station in green](docs/user-guide/media/topology.webp)

**Take it with you.** BunnyUI can have its own private address for your phone, without a token or a proxy. Trace a route and read the signal of each hop, in light or dark. [Open BunnyUI on your phone](docs/user-guide/quick-start.md#open-bunnyui-on-your-phone)

![Two phones show the map with a traceroute above the details of a radio, one in light and one in dark](docs/user-guide/media/phone.webp)

## What sets BunnyUI apart

- **Routes with evidence.** Follow an animated traceroute across radio and MQTT hops. Inspect which links were heard directly, reported by a neighbor, or recorded by a traceroute.
- **One map for all your sources.** Combine Meshtastic radios on USB, Bluetooth, and Wi-Fi with MQTT servers and [supported MeshCore radios](backend/MESHCORE.md).
- **Messages that stay yours.** Search runs on your own server. You choose which channels keep their text, and how long BunnyUI keeps it.
- **One radio, several phones.** Share a radio with the Meshtastic app on your phones, [in your home network or from anywhere](docs/user-guide/connections.md#use-a-meshtastic-phone-app).
- **Updates you can see.** BunnyUI says when there is a new version and what changed, and can install it from the page. [Get a new version](docs/user-guide/updates.md).
- **Automation you can preview.** Try a rule that traces a radio when it is heard again after a day of silence. Review the dry run and set a transmission limit before turning it on.
- **Optional AI with sources.** Ask “Which links got weaker this week?” and open the calculated facts behind the answer. You can also run those calculations locally without AI. [Use Ask and Calculated facts](docs/user-guide/ask.md).
- **Weather alongside mesh history.** Add a site and compare its Open-Meteo precipitation history with signal readings from the same period. Use the comparison to investigate when a link changed. [Compare weather and signal](docs/user-guide/ask.md#compare-weather-and-mesh-history).

## Roadmap

- **Scheduled summaries** for mesh health and conversations you opt in to summarize.
- **Phone notifications** when a summary is ready, from an installable web app.
- **Easier self-hosting** with scheduled backups and visible backup status.
- **[Node management](docs/plans/node-management/README.md)** starts with the [radio fleet](docs/user-guide/radio-management.md). The name, display timeout, modem preset, and restart work on the first [tested radio](docs/plans/node-management/implementation.md#tested-radios), and names also work over the mesh. Next come more radios, more settings, and MeshCore administration.

## Documentation and contributions

[API and architecture](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Container releases](deploy/RELEASING.md)
