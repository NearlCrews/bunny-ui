# BunnyUI

BunnyUI is a self-hosted map and activity dashboard for Meshtastic and MeshCore. See which radios were heard, follow reported packet paths, and inspect the evidence behind each link.

[Install with Docker](#run-bunnyui) · [Read the user guide](docs/user-guide/README.md)

![A traceroute moves across a fictional map. It goes from Hilltop Base through Pine Ridge and Mill Relay, follows a dotted MQTT hop to Lake Station, and returns through Creek Gate, while the panel lists the signal of each hop.](docs/user-guide/media/packet-movement.gif)

## Run BunnyUI

Use a Linux x86-64 host with Git, Docker Engine, and the Compose plugin.

Paste this into a terminal on the Docker host. Git gets the installer and Compose files. Docker pulls the latest stable app and Tailscale publisher images without a registry login.

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git &&
  cd bunny-ui &&
  BUNNY_UI_IMAGE=ghcr.io/nearlcrews/bunny-ui:latest ./deploy/compose.sh up &&
  ./deploy/compose.sh setup-token
```

Open [BunnyUI on the Docker host](http://127.0.0.1:4180/) and use the setup token to create your owner account. Then open **Settings → Connections → Add a connection** to start collecting your own mesh data.

[Connect your first source](docs/user-guide/quick-start.md) · [Docker deployment guide](deploy/README.md)

## See your mesh at work

The mesh in these pictures is fictional.

**Watch packets cross the map.** Turn on **Show packets** to see who sent a message and which radios heard it. Dots mark a hop over MQTT. [Read how to follow packets and routes](docs/user-guide/map-and-packets.md)

![Messages spread from radio to radio on a light map, and a rule traces a route to Lake Station](docs/user-guide/media/live-packets.gif)

**See who hears whom.** The topology draws the mesh as a graph, with or without positions. Your own radios and the one you open stand out.

![A graph of a large fictional mesh, with the connections of Hilltop Base and Lake Station in green](docs/user-guide/media/topology.webp)

**Take it with you.** Trace a route and read the signal of each hop on a phone, in light or dark.

![Two phones show the map with a traceroute above the details of a radio, one in light and one in dark](docs/user-guide/media/phone.webp)

## What sets BunnyUI apart

- **Routes with evidence.** Follow an animated traceroute across radio and MQTT hops. Inspect which links were heard directly, reported by a neighbor, or recorded by a traceroute.
- **One map for multiple sources.** View Meshtastic observations from serial, Bluetooth, TCP, and MQTT alongside supported MeshCore sources.
- **Automation you can preview.** Try a rule that traces a radio when it is heard again after a day of silence. Review the dry run and set a transmission limit before turning it on.
- **Optional AI with sources.** Ask “Which links got weaker this week?” and open the calculated facts behind the answer. You can also run those calculations locally without AI. [Use Ask and Calculated facts](docs/user-guide/ask.md).
- **Weather alongside mesh history.** Add a site and compare its Open-Meteo precipitation history with signal readings from the same period. Use the comparison to investigate when a link changed. [Compare weather and signal](docs/user-guide/ask.md#compare-weather-and-mesh-history).

## Roadmap

- **Scheduled summaries** for mesh health and conversations you opt in to summarize.
- **Phone notifications** when a summary is ready, from an installable web app.
- **Easier self-hosting** with scheduled backups, visible backup status, and upgrade rollback.
- **[Node management](docs/plans/node-management/README.md)** starts with the [radio fleet](docs/user-guide/radio-management.md). The name, display timeout, modem preset, and restart work on the first [tested radio](docs/plans/node-management/implementation.md#tested-radios), and names also work over the mesh. Next come more radios, more settings, and MeshCore administration.

## Documentation and contributions

[API and architecture](docs/README.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) · [Container releases](deploy/RELEASING.md)
