# Connect a radio, server, or phone app

The [Docker installation](../../deploy/README.md#quick-installation) starts with an empty mesh. An administrator manages sources in **Settings → Connections**. A new installation finds Meshtastic radios on a USB cable and in your home network. If yours does not, run `./deploy/compose.sh up --usb` once. For Bluetooth, run `./deploy/compose.sh up --bluetooth`. See [what this allows the containers to do, and how to turn it off](../../deploy/README.md#device-access).

BunnyUI works with Meshtastic 2.8 or newer.

## Choose how BunnyUI listens

- **A Meshtastic radio on USB, Bluetooth, or your network.** Open **Add a connection**. BunnyUI lists the devices on USB and the radios in your network. Select **Connect** beside your radio. If **Is this your radio?** appears, check the reported name and select **Connect** again. If your radio is not in the list, select **Connect something else**, and then **USB cable**, **Bluetooth**, or **Wi-Fi**. There you can search again or enter an address.
- **The public Meshtastic MQTT server.** In **Add a connection**, select **Connect something else** if you see a list of radios. Choose **Public MQTT server**, select the region and any area requested, and choose **Start listening**. BunnyUI listens for what other radios report. Open **See my mesh** to watch the results appear.
- **A private broker or a MeshCore device.** Open **Set up by hand** under **Connections**. Choose **Custom MQTT server** or **MeshCore radio**. For MQTT, save the server, use **Test the connection**, and turn it on after the test. Use an authorized subscription and add channel keys only for data you have permission to read. For MeshCore, follow the [MeshCore connection reference](../../backend/MESHCORE.md) for supported companion and repeater modes.

A radio can appear in **All radios** after another source reports it. Add a direct connection for a radio you will use as a collector or sender. Connect only a Meshtastic radio: the list shows every USB serial device, and another one, such as a 3D printer, can restart when BunnyUI opens it. Before opening that connection, make sure BunnyUI has sole use of its serial port or Bluetooth connection. Coordinate a handoff before taking over a radio already in use.

## Use a Meshtastic phone app

This is for the Meshtastic app itself. To open BunnyUI in the browser of your phone, see [Open BunnyUI on your phone](quick-start.md#open-bunnyui-on-your-phone).

**For a phone in your home network,** first run this on the computer with BunnyUI, with the address of that computer:

```sh
./deploy/compose.sh up --phones 192.168.1.20
```

If you do not know the address, leave it out, and the command suggests one. The port has no password: every device in the network can read the messages of the radio and send as the radio. Never forward it from the internet.

Then, in **Settings → Phone app**, choose a connected Meshtastic radio and review where the phone can connect from. The connection settings show whether apps can send and how many can connect. Confirm **Turn on for my phone** when you're ready. Enter the address shown for that connection in the Meshtastic app as a TCP connection, with port 4403.

**From anywhere,** connect over Tailscale. There are two ways:

- **For your own devices.** First give BunnyUI [its address in Tailscale](quick-start.md#open-bunnyui-on-your-phone). Then open **Tailscale name** on the page of the connection, and choose **Use bunnyui**. Only devices of the Tailscale account that approved BunnyUI can connect, and only one radio can use this name.
- **For several radios or other people.** Each radio gets a name of its own, which needs a Tailscale token. First, prepare [Tailscale access](../../deploy/README.md#names-in-tailscale). In **Add Tailscale name**, enter a short device name such as `roof`.

After the name says **Published**, copy the full address into the Meshtastic app and use port 4403. The **Connected apps** section on a connection's page shows whether the phone reached BunnyUI.

## When a connection goes quiet

1. Open **Settings → Connections** and select the connection. Check whether it is turned on and read the latest status.
2. For USB or Bluetooth, check the device and whether another app already owns the connection. For an address-based radio, check that the host is reachable from the BunnyUI machine. For MQTT, run **Test the connection** on the server's page and check the configured subscriptions.
3. Look at **All radios** after the connection recovers. A radio's **Last heard** reports the newest observation BunnyUI has for it.

[Back to the user guide](README.md) · [Direct connections reference](../../backend/DIRECT.md) · [MQTT reference](../../backend/MQTT.md) · [Phone connections reference](../../backend/VIRTUAL_NODES.md)
