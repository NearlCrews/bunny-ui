# Adding a radio in guided steps

Status: built as stage 4 of milestone 6a, December 26, 2026. The owner approved the screens as mockups 01 to 06, 18, 29, and 30, and decided that BunnyUI may look for radios under `/dev` and on the local network. This page holds the decisions. The stage record holds the evidence. No real radio has been added this way yet.

## What a person does

1. **What do you want to connect?** BunnyUI looks on USB and in the local network at once, and lists what it finds. `Connect` beside a radio is the pick. `Connect something else`, or a search without a result, shows the other ways: USB cable, Bluetooth, Wi-Fi, and `Public MQTT server`.
2. **Which radio?** Only after one of these ways. The [list](#what-tells-radios-apart) helps to tell radios apart.
3. **Enter the Bluetooth pairing code.** Only for a radio that is not paired yet.
4. **Is this your radio?** BunnyUI shows the name that the radio gave. This step does not appear for a new radio on USB that was picked from the first list, because its cable already says which one it is.
5. **Connect.** BunnyUI saves the radio, starts to collect, and shows the result.

`MQTT server` asks for the region and the area, and listens to the public server of the Meshtastic project, or to the person's own MQTT server. It works without a radio, and also beside one: both connections then belong to the same mesh, so a radio that has no internet of its own gets more information as soon as another radio near it passes on what it hears.

| Address                  | Step                                                                            |
| ------------------------ | ------------------------------------------------------------------------------- |
| `/sources`               | The list of connections, in plain words                                         |
| `/sources/add`           | What do you want to connect?                                                    |
| `/sources/add/usb`       | The search for one way. The others are `bluetooth` and `network`                |
| `/sources/add/<check>`   | Everything from opening the radio to the saved connection, from the check's row |
| `/sources/add/internet`  | The region. With the ID of a source at the end, it changes the earlier answer   |
| `/sources/add/<source>`  | The result of the connection to an MQTT server                                  |
| `/sources/settings`      | Set up by hand: the forms with every setting, and the channel passwords         |
| `/sources/settings/<id>` | One connection: its switch, its facts, and its settings                         |

### A radio that only another radio reaches

It needs no connection. The person's own radio hears it, so it is under `All radios`, and requests to it start from its page. The first step and the form for a radio say this in one line.

### Two kinds of MQTT

They have nothing to do with each other, so the interface never uses one name for both.

A topic of an MQTT server includes everything below it: `msh/US/MI` is read as `msh/US/MI/#`. A server that sent nothing yet says so on its page, and points to the topics. Texts of a channel can be read only when its password is saved in BunnyUI too.

| In BunnyUI             | What it is                                                                                                       | Where it is set                                                                                     |
| ---------------------- | ---------------------------------------------------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------- |
| **MQTT server**        | BunnyUI itself connects to a server and reads what other radios share there. It uses no radio, and sends nothing | `Add a connection`, then `MQTT server`                                                              |
| **MQTT of this radio** | The radio itself uses a server. BunnyUI only shows it, and may use it to ask radios that are out of radio range  | In the Meshtastic app. BunnyUI has two switches for it in the settings of the radio, under Advanced |

A new MQTT connection is named after its region and area, such as `MQTT, US, MI`.

The check has its state on the server, and its ID is in the address. So a reload, a lost connection, and `Back` keep the place.

## Three parts

| Part                                           | Does                                                                                                                    | Never does                                                                                  |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| Finder, a process on the host network          | Lists names of USB ports, Bluetooth advertisements, and `_meshtastic._tcp` announcements, only when the setup page asks | Opens a port, connects, pairs, or stores anything. It has no database account and no secret |
| Radio check, a short process of the connectors | Opens the one radio that the person picked, pairs if needed, reads its name, and closes it                              | Writes a setting, transmits, or opens an address that a source already uses                 |
| Setup service in the app                       | Keeps each check, seals the pairing code, and turns a confirmed check into a source                                     | Opens a device, or accepts a radio ID from the browser                                      |

## Finder

- **Channel.** A private Unix socket in a directory that only the finder and the app share. One request names one way, and one answer lists at most 32 radios. The app treats every name as untrusted text: it limits the length and removes control characters.
- **USB.** It reads the links under `/dev/serial/by-id` and keeps those that lead to a `ttyACM` or `ttyUSB` device. It never calls `open` on one. The name of a link has the maker, the board, and the serial number as the board reports them, and its target has the name of the port.
- **Local network.** It asks once for `_meshtastic._tcp` by multicast DNS and collects answers for four seconds. This is a question to the whole local network, not a connection to a radio. The library is `zeroconf`, limited to IPv4 and to private addresses.
- **Bluetooth.** It asks the Bluetooth service of the host to search for the Meshtastic service for eight seconds. Then it stops the search.
- **Before the first choice,** the page reads the names of USB ports, and then asks the network. Bluetooth is asked after the person picks it. A later answer only adds rows below the others, so no row moves under a finger.
- **User.** The finder runs with a user ID of its own, 65534, and shares only the group of its directory. It accepts a request only from itself and from the owner of that directory. With Bluetooth, it has the user ID of the person, because the host decides by the user who may use Bluetooth.
- **Without a finder,** or when a way is not set up, the step says so, and the person can still type an address in the advanced section.

## What tells radios apart

Each row has one name and one short line. The radios that a person can still pick come first.

| The radio                             | Name                       | Line                                          |
| ------------------------------------- | -------------------------- | --------------------------------------------- |
| Used by a connection                  | The name of the connection | `Already connected`, and the board. No button |
| Has a connection that is turned off   | The name of the connection | `Connection turned off`, and the board        |
| New, on USB                           | The board                  | The port and the end of the serial number     |
| New, over Bluetooth or on the network | What the radio announces   | How strong it is, or its address              |

- **The board** has the name that it gives itself, such as `RAKwireless WisCore RAK4631 Board`. Many boards leave this to their USB chip. Then the row names only what the chip proves: `ESP32 board`, `Board with a CP2102 chip`, or `Board with a WCH chip`. Several products have the same chip, so BunnyUI does not guess one.
- **The serial number** never leaves the finder as a separate value, except for its last four characters. The address of a USB port contains it, and only an administrator can read that address. The number `0001` is the one that a CP21 chip has when it leaves the factory, so it does not count as a serial number.
- **A connection that is turned off** gives its name only when the address belongs to one radio: a serial number, a Bluetooth address, or an announced ID. An address on the network can go to another radio. When two such connections match, the row has the name of the board.
- **Boards that look the same** get one hint: unplug one and look again.
- **When a board was plugged in** is not shown. The time of a port changes with its traffic, and the time of its link depends on the version of the host's device manager.

## Radio check

- One row for each check, with the state `queued`, `opening`, `code_needed`, `pairing`, `reading`, `found`, `failed`, `canceled`, or `connected`. A check that has not found a radio ends after five minutes, and the connectors delete every row after one day. Backups leave these rows out.
- It sends one request for the configuration, which is local to the radio and does not transmit. The firmware answers with its ID, then its own name, and then its version. The check stops there and closes the link before it reports `found`. It is not a full handshake, so the source still verifies the radio itself.
- At most two checks run at once. A check has two limits for each way, because a slow connection is not the same as a silent radio. Connecting may take 5 seconds on USB, 10 on the network, and 20 over Bluetooth, where a weak signal makes it slow. After that, the radio has 45, 30, and 60 seconds to say who it is. The check tries to open a radio three times. These limits are fixed, and the interface has no setting for them. A saved radio gets a longer first handshake: 90 seconds, and 300 over Bluetooth.
- **A radio in use.** Before it opens a USB port, the supervisor compares the device number with those of all enabled sources. The numbers are equal even when two names lead to the same port. A match ends the check with `radio_already_connected`, and nothing is opened. A Bluetooth address is compared in the same way. For the network, the supervisor looks up the host names first, so `radio.lan` and its number count as the same place. When a name cannot be looked up within 12 seconds, only the ID can show it. A radio that a source reaches in another way, for example over Wi-Fi while its cable is plugged in, is recognized only by the ID that it gives. The check then closes it again and saves nothing.
- **Pairing.** The radio makes a new code when pairing starts, so the check starts first and then asks for the code. The radio waits about 30 seconds, so BunnyUI stops after 28. A late answer ends the attempt, and the screen offers a new one. When a person stops the check after the pairing, the computer stays paired with the radio. The page of the stopped check says so. The code is sealed with the public key of the connectors, like a broker password, and is removed once it has been used.
- **A radio that the host no longer knows.** The Bluetooth service forgets devices that are not paired. Then the check searches for the picked address again, for at most 20 seconds, before it pairs.
- **Changed identity.** The source is saved with the ID that the check read. The collector already refuses any other radio at that address.
- **What went wrong.** A failed check has one of these codes, and the screen says what to do for each: `radio_unavailable`, `radio_not_allowed`, `radio_in_use`, `radio_no_answer`, `radio_already_connected`, `unsupported_firmware`, `bluetooth_code_wrong`, `bluetooth_code_late`, `bluetooth_pairing_failed`, `check_failed`, and `check_expired`. A failure saves nothing.

## Connecting

A new radio on USB connects without the question `Is this your radio?` when the person pressed `Connect` beside it in the first list. The question stays in every other case: a radio on the network, where any device can announce any name, a radio with an earlier connection, boards that look the same, several mesh groups, a typed address, and a page that was loaded again.

One request turns a check into a source. The server takes the address and the ID from the check, uses the name that the person confirmed, and creates the network `My mesh` when none exists. With one Meshtastic network, it uses that one. With several, the person picks one in the same step. The press on `Connect` is the acknowledgment that no other program uses this radio, which the old form asked for in a separate box. A repeated request returns the same source. If a source with this ID exists and is turned off, the radio returns to that source with its history and its other settings. With several networks, the step then starts with the network of that source.

A radio knows up to a few hundred others, and it sends them all when BunnyUI connects. The map behind the steps keeps still during this time, and the step alone says what happens: connecting, then connected, with the number of radios so far. `See my mesh` closes the steps, and the map then shows the surroundings of the person's own radio.

`MQTT server` asks for the network in the same way. When a person changes the answers, the connection stays in its network. A stored login never goes to another server: a new server without a login loses the old one, and another port or encryption setting on the same server asks for it again. BunnyUI checks the region, the area, the server, and the login before it creates anything.

The [public server](https://github.com/meshtastic/design/issues/167) carries about 100 messages a second for the whole of `msh/US`, so in that region a person has to choose a state, another area, or the whole region. The radios of a state publish below its postal code, such as `msh/US/MI`. In other regions, the area is a field that can stay empty, and the first level is usually the country code. BunnyUI listens to the area and to the places one level below it. A radio that publishes only for the whole region does not appear in the view of a state, and the step says so. The area follows the rules of the firmware: at most 31 bytes with the region, and no spaces, `+`, or `#`.

While BunnyUI waits for a server, the page says what the server is for, that nobody has to wait there, and where the radios will appear. A connection that dropped some reports lately still works, so the page calls it connected: a server sends what it stored at once, and that can be more than the limit for each second.

## Deleting a connection

`Delete connection` is on the page of each connection, beside `Change settings`, and asks first. It removes the settings, the stored sign-in, and the earlier checks, and BunnyUI stops listening. What the connection heard stays, under its name, and expires like everything else. The radio itself does not change. A connection that a phone app uses cannot be deleted before that phone app connection. When BunnyUI may ask other radios over the MQTT of the radio, deleting it also needs `radio:command`.

## API

Every request needs `admin`. Those that write need an `Idempotency-Key` where the table says so. The generated contract defines the fields.

| Route under `/api/v1/radio-setup` | Does                                                                         |
| --------------------------------- | ---------------------------------------------------------------------------- |
| `POST /searches`                  | Asks the finder for one way. It stores nothing                               |
| `POST /checks`                    | Starts a check of one address, with an `Idempotency-Key`                     |
| `GET /checks/{id}`                | Reads the state of a check                                                   |
| `PUT /checks/{id}/code`           | Hands over the Bluetooth code, once                                          |
| `DELETE /checks/{id}`             | Stops a check                                                                |
| `PUT /checks/{id}/connection`     | Turns the found radio into a source. A repeated request returns the same one |
| `POST /internet`                  | Creates or changes a source for the public server, with an `Idempotency-Key` |

## Access to devices

| Way           | What the deployment gives                                      | To whom                                                        |
| ------------- | -------------------------------------------------------------- | -------------------------------------------------------------- |
| USB           | `/dev` read-only, and device rules for the numbers 166 and 188 | The connectors. The finder gets the directory without any rule |
| Bluetooth     | The system bus of the host                                     | The finder and the connectors                                  |
| Local network | The network of the host                                        | The finder                                                     |

The directory comes without the file systems that are mounted inside it, so the open terminals and the shared memory of the host stay out. Docker itself lets every container open a few devices, and a rule cannot take them away: `null`, `zero`, `full`, the two random devices, the tunnel device (10, 200), the terminals (5, 0 and 5, 2, and all of 136), and the console (5, 1). The tunnel device does nothing without the right to administer a network, which no BunnyUI service has. The two terminal devices lead a container only to terminals of its own. The console belongs to root on the host, and the services run as another user. `npm run test:foundation:docker` tries one device of each kind with the rules of both services.

A source may use a serial port only if the deployment names it, as today, or if the deployment allows found ports and the address is a link under `/dev/serial/by-id` that leads to such a device.

## Limits

- Two boards with the same chip and without a serial number of their own share one link under `/dev/serial/by-id`, so the list has only one of them. Unplug the other one first.
- BunnyUI cannot always see that another program uses a USB radio, so the failure screen says `may be using it`.
- Opening a USB port restarts some boards. The check allows 45 seconds.
- A radio with Wi-Fi on usually has Bluetooth off.
- MeshCore radios keep their own setup page. A MeshCore radio on USB does not answer a Meshtastic request, and the screen then says that this is not a Meshtastic radio or that it did not answer.

## Sources

Checked on December 26, 2026: the [order of the first answers](https://github.com/meshtastic/firmware/blob/master/src/mesh/PhoneAPI.cpp), the [network announcement](https://github.com/meshtastic/firmware/blob/master/src/mesh/wifi/WiFiAPClient.cpp), the [pairing code](https://github.com/meshtastic/firmware/blob/master/src/nimble/NimbleBluetooth.cpp), the [Bluetooth settings](https://meshtastic.org/docs/configuration/radio/bluetooth/), and the [limits of the public server](https://meshtastic.org/docs/software/integrations/mqtt/).

Checked on December 27, 2026, for the names of USB chips: the [device rules of PlatformIO](https://github.com/platformio/platformio-core/blob/develop/platformio/assets/system/99-platformio-udev.rules), and the USB controller inside the [ESP32-S3](https://docs.espressif.com/projects/esp-idf/en/stable/esp32s3/api-guides/usb-serial-jtag-console.html) and the [ESP32-C3](https://docs.espressif.com/projects/esp-idf/en/stable/esp32c3/api-guides/usb-serial-jtag-console.html), which is why the row says only `ESP32 board`. The [rules of systemd](https://github.com/systemd/systemd/blob/main/rules.d/60-serial.rules) make the links.

One library is new: [zeroconf 0.154.1](https://pypi.org/project/zeroconf/0.154.1/), with ifaddr 0.2.0, for the question to the local network. Its license is LGPL-2.1-or-later. BunnyUI uses the published package without changes and does not copy its code. The Bluetooth part uses bleak 3.1.0 and dbus-fast 5.2.0, which were already pinned. The devices that every container may open are in the source of [runc](https://github.com/opencontainers/runc/blob/main/libcontainer/specconv/spec_linux.go) and of [Docker](https://github.com/moby/moby/blob/master/daemon/pkg/oci/defaults.go), read on December 27, 2026. Docker describes [mounts inside a mount](https://docs.docker.com/engine/storage/bind-mounts/#recursive-mounts), and BlueZ describes the [agent that answers for a code](https://github.com/bluez/bluez/blob/master/doc/org.bluez.Agent.rst).
