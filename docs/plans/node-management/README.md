# Node management

Implementation roadmap for BunnyUI, based on v0.1.3. Start with a fleet list that answers “Which radios do I have, how am I connected, and what can I change?” Open one radio to see what it reported, change one setting, and check the result. Opening the list or a radio uses information BunnyUI already has. It sends nothing.

The [fleet view](../../user-guide/radio-management.md) and a local Meshtastic name edit are included in v0.1.4. The name read, change, and independent readback use the same collector connection. One [physical radio combination](implementation.md#tested-radios) is qualified in v0.1.5. The same combination has since passed the checks for the display timeout, the modem preset, and a restart, and a MeshCore repeater has passed the check for reading its name. Two radios of that combination have passed the check for a name change over the mesh. A name change on a MeshCore companion is built and waits for a hardware run. Other settings are planned. See the [implementation record](implementation.md#implementation-record) for the measured boundary.

## What an owner could do

Suppose Meadow is attached by USB. The fleet shows Meadow's firmware, its connection, and when it last reported. The owner opens **Manage radio**, reads its name, changes it to Meadow Base, and reviews which radio will change. After the write, BunnyUI reads the name from Meadow again. Its confirmation includes the name the radio actually returned.

Ridge might be visible on the same map through both radio and MQTT. Its fleet entry identifies each observation path. To manage Ridge remotely, an owner needs a supported sending radio, a supported operation, and authorization from Ridge. If there is only observation evidence, its details still work and explain what is missing. If a new radio appears on Meadow's USB port halfway through an edit, the edit stops.

## What the plan covers

| Read next | Use it to answer |
| --- | --- |
| [Operator interface](interface.md) | Where do I start, what does each screen say, and how does it work on a phone? |
| [Meshtastic inventory](meshtastic.md) | Which owner, channel, device, module, security, and maintenance operations exist? Which can be read, edited, or verified locally or remotely? |
| [MeshCore inventory](meshcore.md) | What can a companion, repeater, or room server manage through its own interface or an authorized remote session? |
| [Implementation and acceptance](implementation.md) | What do we build first, which contracts change, and what evidence permits the next step? |

For Meshtastic, the inventory covers the 10 configuration alternatives, 17 module sections, owner and channel fields, and 61 administration message variants in BunnyUI's pinned schema. That includes position sharing, power and sleep, RF settings, MQTT, telemetry, GPIO, security, and maintenance. For MeshCore, it accounts for all 59 companion command IDs in the examined 1.19 firmware, plus role-specific console settings and remote operations. Look there for contacts and channels, repeater coverage and flood regions, room access, radio tuning, and board-specific controls.

The inventories account for settings and actions beyond the first release. An upstream field or command earns a place in the inventory. It earns an editable control only after its target, authority, meaning, effects, and verification are established for that connection and firmware. A firmware upgrade or new protocol plugin goes through the same inventory check. Unsupported, read-only, write-only, and untested entries must remain distinguishable.

## Which connection can do what?

| How the node appears | Proposed management behavior |
| --- | --- |
| A connected Meshtastic physical radio | Use its existing authenticated or owner-verified serial, Bluetooth, or TCP source. Check the exact target, firmware, role, build features, and local access policy. Start here with a name read and edit. |
| A remote Meshtastic node heard by a physical gateway | Offer a deliberate on-air read through a named gateway after checking target authorization prerequisites. Writes need the target's authorization, a current session where required, and operation-specific proof. Show local enrollment instructions if trust has to be established at the radio. |
| A Meshtastic node seen through MQTT | An observation or a broker acknowledgment alone supplies no administration authority. A gateway-assisted MQTT route is a separate candidate only after it proves the target, configured path, and target response for the operation. No automatic retry through a different route. |
| A local MeshCore companion | Use the source owner's binary companion session. Negotiate the protocol version and supported command and response types. Advertise individual settings and contact or channel operations by capability. |
| A local MeshCore repeater or room server | Treat each firmware role and its local console as a separate adapter. Start with typed reads. Qualify each write against that role's build, command grammar, and response. Remote console access has different prerequisites. |
| A remote MeshCore node | Distinguish a companion that has granted its controlling contact remote access from a repeater or room with an administrator session or ACL. Remote support needs a verified companion sender, target identity, and a reply that can be attributed to that target. |
| A virtual phone endpoint or Tailscale name | Show the underlying source if the owner can manage it. Existing phone-app permissions keep their own scope and expiry. Publishing a name grants no additional authority to change a radio. |
| An imported, simulated, offline, or unrecognized node | Show the available facts, their age, and the reason live management is unavailable. Simulators exercise the workflow in isolated tests. Future adapters must declare and prove each capability. |

A transport name alone cannot identify an administration surface. For example, a TCP connection can end at a physical radio, a supported serial bridge, or a virtual phone endpoint. Resolve that distinction before offering a write. A history link between two identities on the same protocol and network never redirects a command. Radios on different protocols retain separate identities.

### Additional transports and builds

Meshtastic also documents network access in its web client and WebSocket support on compatible firmware. Inventory HTTP(S) and WS(S) as candidate server-side source adapters. Each needs its own device/build test, access policy, single-client ownership, and disconnect/reconnect evidence. The browser would call BunnyUI's API and the source process would own the radio connection. A host's TLS or VPN settings belong under connection setup. [Meshtastic client protocol](https://meshtastic.org/docs/development/device/client-api/) · [web client connections](https://meshtastic.org/docs/software/web-client/) · [WebSocket transport](https://meshtastic.org/docs/software/android/developer/transport/)

MeshCore also has specialty firmware. Give each build a named inventory entry and evidence requirement. A working companion command, a shared board type, or a working repeater console cannot establish support for a sensor, stand-alone client, or modem. The same rule applies to future protocol plugins. [MeshCore firmware roles](https://github.com/meshcore-dev/MeshCore) · [MeshCore clients and transports](https://github.com/meshcore-dev/meshcore-cli)

## Next steps

The fleet and local name workflow have passed fictional-radio and browser tests. The name workflow has also passed a rename and restoration on the [firmware simulator](../../../experiments/firmware-simulator/README.md#verify-a-local-radio-name-change). Version 0.1.5 adds explicit enrollment for this operation. The workflow has also passed on a [physical Heltec V4 over USB](implementation.md#tested-radios).

| Order | Deliverable | Evidence needed to finish |
| --- | --- | --- |
| 1 | **Local name enrollment, included in v0.1.5.** An administrator can allow or revoke name reads and changes for a verified source with a qualified hardware, role, firmware, and transport combination. The tested combinations ship with BunnyUI and name no particular radio. | Database and fictional-radio tests cover stale approvals, firmware or identity changes, offline revocation, and revocation during an edit. A new enrollment requires a fresh name read. |
| 2 | **Qualify the Meshtastic long name on physical radios. Passed for one Heltec V4 over USB.** Obtain the operator's approval for a specific spare and connection. Start with one direct serial connection, verify identity, and keep a private baseline. Through the same collector, read the name, preview a temporary name, apply it, read it back, and restore the original. | Compare the full owner record after restoration, including identity and unchanged fields. Confirm passive collection resumes. If the firmware would rewrite a legacy ID, record the read-only result. Publish the tested combination and outcome with device identifiers removed. Qualify TCP and Bluetooth separately. |
| 3 | **Add a second local Meshtastic setting. [Built](implementation.md#display-timeout), and passed for one Heltec V4 over USB.** Start with the display timeout on a build that reports a display. Show its units and the meaning of zero for that build. Read the complete display section, preview one change, and verify it through a fresh read. | Fixture cases cover limits, special values, missing display support, stale reads, and unknown fields. Verify every untouched field survives and the previous value can be restored. Run the production bundle budget before adding the next section. |
| 4 | **Add local MeshCore management. [Built for names](implementation.md#meshcore-names). Reading passed for one repeater over USB. No companion has been tested on hardware.** Begin with a companion identity and name read through the existing source connection. Add a name edit when the companion can confirm it. Qualify repeater and room-server console reads separately. | Verify the target's complete identity, separate unsolicited events from replies, and test a disconnect after a write. A successful companion test enables only the tested companion capability. |
| 5 | **Qualify remote administration. [Built for names](implementation.md#remote-names). Passed for one Heltec V4 through another. No MeshCore radio has been tested over the mesh.** Start with one deliberate read from a named remote target through a verified sender. Then try one reversible edit. Test Meshtastic and MeshCore independently. | Two fictional targets exercise authorized and refused requests, a reply from the wrong target, a stale session, and a lost reply. Require target readback before reporting success. Test MQTT-assisted delivery separately from direct radio delivery. |
| 6 | **Handle settings that can cut off access or erase data. [Built for the modem preset and a restart](implementation.md#settings-that-can-cut-off-access). Both passed for one Heltec V4 over USB.** Use the protocol inventories to prioritize RF and channel changes, credentials, restarts, and resets. Document how the owner can reconnect locally before enabling each operation. | Exercise partial completion, interrupted writes, recovery, and fresh identity verification after reconnect. Publish the supported combinations and any operation that still requires the device's own tool. |

Each step uses the shared command queue, access policy, lazy settings screens, and [implementation exit checks](implementation.md#implementation-slices-and-exit-checks). Update the user guide and compatibility record as each capability becomes available.
