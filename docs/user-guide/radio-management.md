# Find a radio and check what BunnyUI knows

Open **Settings → Advanced → Radio management**. Search by radio name or ID. Open **Filter radios** to narrow the list by protocol, mesh group, or verified connection. From a selected radio on the map, use **More about this radio → Manage radio** to open its record directly.

![Radio management showing the first 25 radios in a fictional fleet, with search and filters](media/radio-management.png)

Select a radio to see its identity and the evidence behind each fact.

- **Last heard** records traffic attributed to this radio. A gateway can stay connected while a remote radio goes quiet.
- **Connections and observations** identifies how each source saw the radio. A direct connection, an MQTT observation, and a report from another radio have different meanings.
- **Firmware** comes from reports about this specific radio. Open the report details when versions differ. An unknown version means BunnyUI has no attributable report.
- **Management** shows what this installation can do with that radio. Browsing, searching, and opening details use stored information. None of those actions sends a packet.

## Allowing name access

The local Meshtastic name editor has been tested with a simulated radio. The shipping configuration has no hardware-qualified name editor yet. A radio can be connected and appear here while its settings remain unavailable. MeshCore radios and radios heard through MQTT can be inspected in the fleet.

From the live Meshtastic radio’s details, open **Radio name access**. Check the radio and the named connection. If the connection is unavailable, the page explains why. When BunnyUI has verified that exact hardware, firmware, and connection, an administrator with radio command permission can choose **Allow name reads and changes**. This saves permission in BunnyUI. It sends no command to the radio.

To revoke permission, open **Radio name access → Remove name access**. You can remove permission while the radio is disconnected. A bookmark to its access page also works if the radio leaves the fleet. If the connection or permission changes while you are reviewing it, BunnyUI shows the updated access. Review the connection again before choosing an action.

## Changing a name

If you open management from a paused or historical map view, return to live radio details before requesting a read or change.

Some Meshtastic radios retain an older ID in their owner record. BunnyUI can read their name when the radio identity checks out. It keeps the name read-only if the firmware would also change that stored ID.

Once you have allowed access, return to the radio’s details and choose **Radio name → Read name from radio**. The editor uses a recent read from that specific radio. Review the current and proposed names and the sending connection before choosing **Apply name change**. The radio may announce its new name to the mesh.

The receipt shows the name read back from the radio. If a change has an unknown outcome, check the receipt and read the name again when the connection returns. Submitting the same change again could repeat a write that already succeeded. A queued request can be canceled before it starts.
