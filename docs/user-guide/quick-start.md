# Install BunnyUI and connect your mesh

You need a 64-bit Linux computer, Git, [Docker Engine, and the Compose plugin](https://docs.docker.com/engine/install/). Use an account that can run `docker` without `sudo`.

BunnyUI should work on a 64-bit Raspberry Pi 4 or 5 with 4 GB of memory. It has not been tested on one yet, so [tell us how it went](https://github.com/NearlCrews/bunny-ui/issues). The [Raspberry Pi notes](../../deploy/README.md#raspberry-pi) have the details.

## Start BunnyUI

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git
cd bunny-ui
./deploy/compose.sh up
```

The last command downloads the newest release, starts it, and prints a setup token. To use radios on a USB cable or over Bluetooth, add `--usb` or `--bluetooth` to it. You can also do that later, and BunnyUI remembers it.

Open [http://127.0.0.1:4180](http://127.0.0.1:4180/) on the same computer, and paste the token into **Setup token**. Choose a **Username** and a **Password** of at least 12 characters, then select **Create owner account**. The token works once. Sign in with your username and password on later visits.

![The initial owner setup form with empty token, username, and password fields](media/owner-setup.webp)

## Connect your mesh

1. Select **Connect a radio** on the first page. Later, you find it under **Settings → Connections → Add a connection**.
2. Choose how BunnyUI reaches your mesh:
   - **Wi-Fi** connects a Meshtastic radio by its address, such as `192.168.1.50`. After a start with `--usb`, BunnyUI can also search your network for it.
   - **USB cable** and **Bluetooth** list the radios that they find, after a start with `--usb` or `--bluetooth`.
   - **Public MQTT server** needs no radio. It shows the Meshtastic mesh in your area.
3. Open **Map**. Radios appear as they are heard, which can take a few minutes on a quiet mesh.

![The Add a connection panel in a default Docker installation](media/add-connection.webp)

For a private MQTT server or a MeshCore radio, see [Connect a radio, server, or phone app](connections.md).

## Open BunnyUI from another computer

BunnyUI answers only on the computer that runs it, so nobody else on the network can reach it. For a quick look from another computer, open a tunnel there and keep it running. Replace `you@host` with your account and the name of the computer that runs BunnyUI:

```sh
ssh -L 4180:127.0.0.1:4180 you@host
```

Then open [http://127.0.0.1:4180](http://127.0.0.1:4180/) on that computer. For phones and daily use, set up [HTTPS through a proxy](../../deploy/README.md#https-through-a-trusted-proxy).

## Stop, update, and back up

Run these in the `bunny-ui` folder:

| To | Run |
| --- | --- |
| Stop, and keep your data | `./deploy/compose.sh down` |
| Start again | `./deploy/compose.sh up` |
| Update | `./deploy/compose.sh update` |
| Back up the database | `./deploy/compose.sh backup` |
| Return to a backup | `./deploy/compose.sh restore BACKUP`, with the directory that the backup named |
| See the logs | `./deploy/compose.sh logs -f` |

An update makes a backup when it changes the database. If the new version does not start, the one from before comes back with its data. BunnyUI also starts again by itself after a restart of the computer, when Docker does.

## If something does not work

- **The port is already taken.** Choose another one: `BUNNY_UI_APP_PORT=4190 ./deploy/compose.sh up`. BunnyUI remembers it.
- **Permission denied for the Docker socket.** Your account cannot use Docker yet. See [Docker's steps after the installation](https://docs.docker.com/engine/install/linux-postinstall/).
- **You lost the setup token.** `./deploy/compose.sh setup-token` shows it again.
- **No radio found on USB.** Close other programs that use the radio. A cable that only charges does not work.

The [Docker deployment guide](../../deploy/README.md) has all settings.

[Back to the user guide](README.md)
