# Install BunnyUI and connect your mesh

You need a 64-bit Linux computer, Git, [Docker Engine 26 or later, and the Compose plugin](https://docs.docker.com/engine/install/). A Meshtastic radio needs version 2.8 or newer. Use an account that can run `docker` without `sudo`.

BunnyUI should work on a 64-bit Raspberry Pi 4 or 5 with 4 GB of memory. It has not been tested on one yet, so [tell us how it went](https://github.com/NearlCrews/bunny-ui/issues). The [Raspberry Pi notes](../../deploy/README.md#raspberry-pi) have the details.

## Start BunnyUI

If the computer has no screen, such as a Raspberry Pi, read [the part for it](#start-on-a-computer-without-a-screen) before you run the last command.

```sh
git clone --depth 1 https://github.com/NearlCrews/bunny-ui.git
cd bunny-ui
./deploy/compose.sh up
```

The last command downloads the newest release, starts it, and prints a link. If something is missing, such as Docker, it says what to do.

Open the link on the same computer. Choose a **Username** and a **Password** of at least 12 characters, then select **Create owner account**. The link works once, so keep it private until then. On later visits, open [http://127.0.0.1:4180](http://127.0.0.1:4180/) and sign in.

![The Set up BunnyUI page with empty username and password fields](media/owner-setup.webp)

### Start on a computer without a screen

With [Tailscale](https://tailscale.com), a private network for your own devices, you can set up BunnyUI from your phone or another computer. First install the Tailscale app there and sign in. Then start BunnyUI like this, for example over SSH:

```sh
./deploy/compose.sh up --tailscale
```

1. The command prints a link to Tailscale. Open it on any device, sign in with the same account, and approve BunnyUI.
2. The command continues by itself. If your network still lacks a setting, it names the setting and links to it.
3. At the end, it prints the link to create your account. Open it on a device that uses your Tailscale network.

BunnyUI gets the name `bunnyui`. For another one, add it to the command, such as `up --tailscale ridge`. Without Tailscale, [open a tunnel](#open-bunnyui-from-another-computer) instead.

## Connect your mesh

After you create your account, BunnyUI looks for radios on USB and in your home network, and lists them.

1. Select **Connect** beside your radio. Pick only a Meshtastic radio: another device on USB, such as a 3D printer, can restart when BunnyUI opens it.
2. If BunnyUI asks **Is this your radio?**, check the name, and select **Connect** again.
3. Select **See my mesh**. Radios appear as they are heard, which can take a few minutes on a quiet mesh.

![The list of radios, with one on a USB port and one in the home network](media/add-connection.webp)

If your radio is not in the list, select **Connect something else**:

- **USB cable** searches again. Plug the radio into the computer that runs BunnyUI.
- **Bluetooth** needs one command first: `./deploy/compose.sh up --bluetooth`.
- **Wi-Fi** also takes the address of a radio, such as `192.168.1.50`.
- **Public MQTT server** needs no radio. It shows the Meshtastic mesh in your area.

To add another radio later, open **Settings → Connections → Add a connection**. To stop BunnyUI from looking for radios, run `./deploy/compose.sh up --no-usb`.

For a private MQTT server or a MeshCore radio, see [Connect a radio, server, or phone app](connections.md).

## Open BunnyUI on your phone

BunnyUI can join your [Tailscale](https://tailscale.com) network with its own address. Tailscale is free for personal use. Nobody on the public internet can open that address, and you still sign in to BunnyUI.

1. After your first radio, select **Open it on your phone too**. Later, find it under **Settings → Other devices**.
2. Keep the name `bunnyui` or choose another, and select **Continue with Tailscale**.
3. Select **Open Tailscale**, sign in or create an account, and approve BunnyUI there. If your network still lacks a setting, BunnyUI names it and links to it.
4. On your phone, install the Tailscale app, and sign in with the same account. Then scan the code that BunnyUI shows.

Use the whole address, such as `https://bunnyui.YOUR-NETWORK.ts.net`. The name and the name of your Tailscale network appear in a public list of certificates.

Tailscale ends the sign-in of BunnyUI after 180 days. To keep the address, follow the link to your machines at Tailscale, and choose **Disable key expiry** for BunnyUI. To approve it again after the end, open BunnyUI on the computer that runs it, or run `./deploy/compose.sh up --tailscale` there.

## Open BunnyUI from another computer

Without Tailscale, BunnyUI answers only on the computer that runs it, so nobody else on the network can reach it. For a quick look from another computer, open a tunnel there and keep it running. Replace `you@host` with your account and the name of the computer that runs BunnyUI:

```sh
ssh -L 4180:127.0.0.1:4180 you@host
```

Then open [http://127.0.0.1:4180](http://127.0.0.1:4180/) on that computer. For daily use without Tailscale, set up [HTTPS through a proxy](../../deploy/README.md#https-through-a-trusted-proxy).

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

- **The port is taken.** Choose another one: `BUNNY_UI_APP_PORT=4190 ./deploy/compose.sh up`. BunnyUI remembers it.
- **Your account may not use Docker.** See [Docker's steps after the installation](https://docs.docker.com/engine/install/linux-postinstall/).
- **You lost the link.** Run `./deploy/compose.sh up` again. It shows the link until your account exists.
- **No radio found on USB.** Try another cable, because some only charge.
- **The radio is in the list but does not answer.** Close other programs that use it.
- **No radio found in your network.** Check that its Wi-Fi is on in the Meshtastic app, or enter its address.
- **BunnyUI did not start.** If the search for radios is the reason, `./deploy/compose.sh up --no-usb` starts without it.

The [Docker deployment guide](../../deploy/README.md) has all settings.

[Back to the user guide](README.md)
