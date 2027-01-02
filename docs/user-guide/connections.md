# Connect a radio, server, or phone app

The [Docker installation](../../deploy/README.md#quick-installation) starts with an empty mesh. An administrator manages sources in **Settings → Connections**. The default installation supports MQTT and radios by network address. To use radios on USB or to search your network, start it once with `./deploy/compose.sh up --usb`. For Bluetooth, use `--bluetooth`. See [what this allows the containers to do](../../deploy/README.md#device-access).

## Choose how BunnyUI listens

- **A Meshtastic radio on USB, Bluetooth, or your network.** Open **Add a connection** and choose **USB cable**, **Bluetooth**, or **Wi-Fi**. Pick the device or enter its address if prompted. When **Is this your radio?** appears, check the reported identity and select the button labeled **Connect** followed by that radio's name.
- **The public Meshtastic MQTT server.** In **Add a connection**, choose **Public MQTT server**, select the region and any area requested, and choose **Start listening**. BunnyUI listens for what other radios report. Open **See my mesh** to watch the results appear.
- **A private broker or a MeshCore device.** Open **Set up by hand** under **Connections**. Choose **Custom MQTT server** or **MeshCore radio**. For MQTT, save the server, use **Test the connection**, and turn it on after the test. Use an authorized subscription and add channel keys only for data you have permission to read. For MeshCore, follow the [MeshCore connection reference](../../backend/MESHCORE.md) for supported companion and repeater modes.

A radio can appear in **All radios** after another source reports it. Add a direct connection for a radio you will use as a collector or sender. Before opening that connection, make sure BunnyUI has sole use of its serial port or Bluetooth connection. Coordinate a handoff before taking over a radio already in use.

## Use a Meshtastic phone app

In **Settings → Phone app**, choose a connected Meshtastic radio and review where the phone can connect from. The connection settings show whether apps can send and how many can connect. Confirm **Turn on for my phone** when you're ready. Enter the address shown for that connection in the Meshtastic app as a TCP connection.

**In your home network,** run this on the computer with BunnyUI, with the address of that computer:

```sh
./deploy/compose.sh up --phones 192.168.1.20
```

If you do not know the address, leave it out, and the command suggests one. The port has no password: every device in the network can read the messages of the radio and send as the radio. Never forward it from the internet.

**From anywhere,** connect over Tailscale. First, prepare [Tailscale access](../../deploy/README.md#names-in-tailscale). New Docker installations include the publisher. Older installations can enable it during an upgrade. In **Add Tailscale name**, enter a short device name such as `roof`. After the name says **Published**, copy the full MagicDNS address into the Meshtastic app and use port 4403. The **Connected apps** section on a connection's page shows whether the phone reached BunnyUI.

## When a connection goes quiet

1. Open **Settings → Connections** and select the connection. Check whether it is turned on and read the latest status.
2. For USB or Bluetooth, check the device and whether another app already owns the connection. For an address-based radio, check that the host is reachable from the BunnyUI machine. For MQTT, run **Test the connection** on the server's page and check the configured subscriptions.
3. Look at **All radios** after the connection recovers. A radio's **Last heard** reports the newest observation BunnyUI has for it.

[Back to the user guide](README.md) · [Direct connections reference](../../backend/DIRECT.md) · [MQTT reference](../../backend/MQTT.md) · [Phone connections reference](../../backend/VIRTUAL_NODES.md)
