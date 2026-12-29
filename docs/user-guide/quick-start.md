# Install BunnyUI and connect your mesh

Use a Linux x86-64 host with Git, Docker Engine, and the Compose plugin.

## Start BunnyUI

Paste this into a terminal on the Docker host. Git gets the installer and Compose files. Docker pulls the latest stable image without a registry login.

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git &&
  cd bunny-ui &&
  BUNNY_UI_IMAGE=ghcr.io/nearlcrews/bunny-ui:latest ./deploy/compose.sh up &&
  ./deploy/compose.sh setup-token
```

Open [BunnyUI on the Docker host](http://127.0.0.1:4180/). Paste the value printed by the last command into **Setup token**. Choose a **Username** and a **Password** of at least 12 characters, then select **Create owner account**. The token works once. Sign in with your username and password on later visits.

![The initial owner setup form with empty token, username, and password fields](media/owner-setup.webp)

## Start collecting

1. Open **Settings → Connections → Add a connection**.
2. Choose a **Public MQTT server** to listen to the Meshtastic mesh in your area, or choose **Wi-Fi** and enter the address of your network-connected radio. For a private broker, use **Set up by hand → Custom MQTT server** from **Connections**.
3. Once observations arrive, open **Map** to see your mesh.

![The Add a connection panel in a default Docker installation](media/add-connection.webp)

USB and Bluetooth radios need [device access for the Docker containers](../../deploy/README.md#device-access). For the setup steps for each source, see [Connect a radio, server, or phone app](connections.md).

## Stop and return

From the checkout, run:

```sh
./deploy/compose.sh down
```

The database is kept for the next time you run `BUNNY_UI_IMAGE=ghcr.io/nearlcrews/bunny-ui:latest ./deploy/compose.sh up`. If port 4180 is already in use, see the [Docker deployment guide](../../deploy/README.md#quick-installation) for port settings, storage, and remote access.

[Back to the user guide](README.md)
