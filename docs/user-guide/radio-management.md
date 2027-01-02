# Find a radio and check what BunnyUI knows

Open **Settings → Advanced: expert views, rules, and sharing → Radio management**. Search by radio name or ID. Open **Filter radios** to narrow the list by protocol, mesh group, or verified connection. From a selected radio on the map, use **More about this radio → Manage radio** to open its record directly.

![Radio management beside a fictional map, with a search field, filters, and a list of radios with their connection, firmware, and last contact](media/radio-management.webp)

Select a radio to see its identity and the evidence behind each fact.

- **Last heard** records traffic attributed to this radio. A gateway can stay connected while a remote radio goes quiet.
- **Connections and observations** identifies how each source saw the radio. A direct connection, an MQTT observation, and a report from another radio have different meanings.
- **Firmware** comes from reports about this specific radio. Open the report details when versions differ. An unknown version means BunnyUI has no attributable report.
- **Management** shows what this installation can do with that radio. Browsing, searching, and opening details use stored information. None of those actions sends a packet.

## Allowing name access

BunnyUI can change the name of a Heltec V4 with Meshtastic 2.8.4.069a8b4 and the client role, connected by USB. That exact combination was tested on a physical radio. Other boards, firmware builds, roles, and connection types show why the name is read-only. A radio can be connected and appear here while its settings remain unavailable. Radios heard through MQTT can be inspected in the fleet.

BunnyUI can also read the name of a MeshCore repeater. This was tested on a RAK 3401 with MeshCore v1.19.0-a292187, connected by USB. It can change the name of a MeshCore companion too, but no companion has passed the test on real hardware yet, so their names are read-only for now. The [list of tested radios](../plans/node-management/implementation.md#tested-radios) shows the current state.

From the live radio’s details, open **Radio name access**. Check the radio and the named connection. If the connection is unavailable, the page explains why. When BunnyUI has verified that exact hardware, firmware, and connection, an administrator with radio command permission can choose **Allow reads and changes**. This saves permission in BunnyUI. It sends no command to the radio.

The radio can keep serving a phone app or MQTT meanwhile. If the app is in the middle of saving several settings, a name read or change waits until it finishes. A request that waits longer than a minute expires without changing the radio. A name change also expires when the name that you read is more than five minutes old.

To revoke permission, open **Radio name access → Remove access**. You can remove permission while the radio is disconnected. A bookmark to its access page also works if the radio leaves the fleet. If the connection or permission changes while you are reviewing it, BunnyUI shows the updated access. Review the connection again before choosing an action.

## Changing a name

If you open management from a paused or historical map view, return to live radio details before requesting a read or change.

Some Meshtastic radios retain an older ID in their owner record. BunnyUI can read their name when the radio identity checks out. It keeps the name read-only if the firmware would also change that stored ID.

Once you have allowed access, return to the radio’s details and choose **Radio name → Read name from radio**. The editor uses a recent read from that specific radio. Choose **Review changes**, and check the current and proposed names and the sending connection before choosing **Apply name change**. After the check, a Meshtastic radio restarts, which takes a few seconds, and it may announce its new name to the mesh.

The receipt shows the name read back from the radio. If a change has an unknown outcome, check the receipt and read the name again when the connection returns. Submitting the same change again could repeat a write that already succeeded. A queued request can be canceled before it starts.

## Reading a name over the mesh

A radio without its own connection can answer through a radio that you connected to BunnyUI. This was tested with two Heltec V4 radios with Meshtastic 2.8.4.069a8b4 and the client role, one of them connected by USB. Without such a connected radio, the details of other radios show no **Remote name** link. The [list of tested radios](../plans/node-management/implementation.md#tested-radios) shows the current state.

Permission has its own page, **Remote name access**. Before you allow it, the page names the connected radio that will send the requests, and the public key that replies must match.

- **A Meshtastic radio** must already list the connected radio’s public key as an administrator. Add the key in the phone app, on the radio that you want to manage. BunnyUI can then read the name, and change it on a tested combination.
- **A MeshCore repeater** must already know your companion, or accept guests without a password. BunnyUI can only read its name. No companion has passed this test on real hardware yet, so this is not available for now.

A request over the mesh uses airtime and can take two minutes. A radio that is out of reach and a MeshCore repeater that refuses your companion look the same, because neither one answers. A reply that came through MQTT does not count. If the result of a change is unknown, wait a minute and read the name again.

## Changing the display timeout

The display timeout is how long the radio’s screen stays on. BunnyUI can read and change it on the Heltec V4 combination that was tested for names. Details of other radios show no **Display timeout** link. The [list of tested radios](../plans/node-management/implementation.md#tested-radios) shows the current state.

The steps match a name change:

1. Open **Display timeout access** and choose **Allow reads and changes**. Name access does not include this permission.
2. Return to the radio’s details, and choose **Display timeout → Read timeout from radio**.
3. Choose a duration, and then **Review changes**.
4. Choose **Change timeout and restart radio**.

The radio restarts to apply the change. It hears and sends nothing until it is back, and phone apps cannot use it for that time. The receipt shows **Saved. Waiting for the radio to restart**. When the radio returns, BunnyUI reads the timeout again and shows what the radio reported. If the radio stays away for three minutes, the outcome is unknown. Read the timeout again when it returns.

**Firmware default** is a saved zero. The radio then uses the duration that its firmware chose, which the list shows in parentheses. **As long as possible** is about 24 days, because the firmware shortens longer values.

## Changing the modem preset or restarting a radio

These two changes can take a radio off its mesh or stop it for a moment. They work on the Heltec V4 combination that was tested for names. Details of other radios show no **Modem preset** or **Restart** link. The [list of tested radios](../plans/node-management/implementation.md#tested-radios) shows the current state.

Each one has its own access page. The confirmation says what stops working and how to get the radio back. To continue, type the last four characters of the radio’s ID.

**Modem preset.** All radios of one mesh need the same preset. After a change, the radio hears only radios with the new preset. The connection to BunnyUI keeps working, because it does not use the radio path. To return to the mesh, choose the earlier preset again. BunnyUI can only read a preset that it does not offer, such as Long Turbo, because it could not set the radio back to it. If you want to move a whole mesh, change the radios that you reach over the mesh first, and the connected radio last.

**Restart.** The radio keeps its settings. It hears and sends nothing until it is back, usually within a minute. BunnyUI connects again and checks that the radio counted a new start. If the radio does not come back, disconnect its power and its cable, wait a few seconds, and connect them again. If it then has another port, choose that port in the settings of the connection.

BunnyUI does not change regions, channels, keys, passwords, or network settings, and it does not reset or update a radio. Use the phone app or the firmware’s own tool for those. The [full list](../plans/node-management/implementation.md#settings-that-can-cut-off-access) explains why.
