# Radio commands and transmission limits

Status: remote commands and automation are confirmed requirements. The owner decided on December 23, 2026, that commands come from a physical radio. The limits and capability rules below are engineering defaults from the same date. The [rules guide](../../backend/RULES.md) and the [command guide](../../backend/COMMANDS.md) describe what is implemented. Firmware behavior comes from [source review](../research/2026-12-23-protocol-behavior.md), not hardware tests.

## Command outcomes

| Evidence | State shown |
| --- | --- |
| The API stored the command | Accepted |
| The command is waiting for its source or for pacing | Queued, with the earliest send time |
| The source process handed the command to its radio | Dispatched |
| The broker acknowledged the packet, or returned it to a subscription | Broker accepted |
| Another gateway uplinked the same packet ID after hearing it over RF | Gateway handled |
| The radio reported the transmission | Transmitted |
| A matching reply or routing acknowledgment arrived | Completed |
| The response period ended | No response |
| The firmware or coordinator refused | Rejected, with the reason |
| The radio accepted a setting and restarts to apply it | Restarting, until a new connection reads the setting |
| The owner process died after dispatch | Outcome unknown |

`No response` does not mean that a link failed. A stage without evidence stays unknown. `Expired` and `Canceled` apply only before dispatch.

For diagnostics, a target routing acknowledgment records delivery evidence but does not supply the requested information. A diagnostic reaches `Completed` only when its matching decoded response arrives. Preserve the response's authenticity class; correlation alone does not authenticate a sender. A future message delivery profile can use a matching target acknowledgment without pretending that it returned diagnostic data. Broker echoes and self-acknowledgments never complete a command.

## Firmware limits

The coordinator stays at or below the limits of the pinned firmware. Otherwise a radio drops the request silently and the rule looks broken.

| Operation | Firmware limit | BunnyUI default |
| --- | --- | --- |
| Traceroute, for each connected client | One per 30 seconds | One automated traceroute per source every 3 minutes, and one per target every 3 hours |
| Text, for each connected client | One per 2 seconds | Same, with rule cooldowns in addition |
| Position, telemetry, waypoint, and alert | One per 10 seconds | Same |
| Neighbor Info request | A node ignores a second request within 3 minutes | One per target every 4 hours |
| Neighbor Info broadcast | Every 6 hours by default, 4 hours at minimum | Passive collection only |
| Hop limit | 7 at most | Never above the source's configured value, also for a rule |

Additional rules:

- No automated transmission starts while the source reports channel utilization above 25% or an exhausted duty cycle.
- Each source and each network has an airtime budget for automation: 18 and 36 seconds in any hour by default. Per-sender cooldowns are not sufficient, because sender IDs can be forged and rotated.
- One source answers a logical message unless the rule explicitly selects more.
- A rate-limit or routing error is a distinct outcome and is never retried immediately.
- The rule editor shows the effective limit and the earliest next run, so a skipped action has a visible reason.

## Channel messages

A rule can answer the channel message that started it with a tapback or a fixed text. The target is the channel, so the packet asks for no acknowledgment. Such a command can reach `Broker accepted`, `Gateway handled`, or `Transmitted`, and never `Completed`. Its ordinary end is `No response`, which the interface shows as `Sent, no delivery confirmation`. It is never sent again automatically. A person sends text through [messaging](../../backend/MESSAGES.md), which uses the same queue.

## Rule input safety

Radio senders and MQTT publishers can claim any identity. Rules therefore follow these limits:

- Only live observations can trigger a transmission. Cache snapshots, retained messages, delayed records, imports, and possible replays cannot.
- Input that arrived only through MQTT does not trigger a transmission unless the rule opts in.
- Message content never triggers a configuration change.
- A node with an unresolved key change is not a target for direct messages, administration, or automation until it is reviewed.
- Text matching uses RE2 syntax, which runs in linear time. Python's `re` module has no timeout, so one poor pattern could stall the worker. Pattern length is limited, and unsupported constructs such as backreferences are validation errors. The `google-re2` package publishes Python 3.14 wheels.
- All templates are installed disabled. Enabling a rule that transmits or deletes shows the estimated sends per day or the number of affected records.

## LoRa-only remote nodes

BunnyUI can use an explicitly authorized physical gateway for supported remote operations on a radio reachable over LoRa.

Commands and requests originate from the gateway radio's actual identity through the normal coordinated queue, pacing, permission, and outcome policies. A successful targeted response proves that operation's reply path. Shared channel and LoRa settings, reachability, and target authorization remain prerequisites. No radio settings change automatically to make a path work. Initial hardware acceptance starts with a read-only remote request after a scoped gateway handoff.

The supported operation catalog covers messages, position and telemetry requests, traceroutes, and authorized remote administration where the pinned firmware and client support it. Reading remote configuration is still a radio transmission and uses the same airtime controls. Neighbor reports can describe the remote radio's reported neighborhood; they do not supply an uncensored stream of everything the remote radio receives. Gateway observations, remote reports, and direct-source observations keep distinct provenance.

This is remote operation through a physical gateway, not a general tunnel for the remote radio's complete local PhoneAPI. The named TCP endpoint keeps transport selection in BunnyUI. The [virtual-node contract](virtual-node.md#lora-only-remote-access) therefore requires a tested client session profile and separates the logical target from the actual sender. Do not synthesize the remote radio's private keys, full local configuration, or unobserved radio traffic. Unsupported client operations explain the missing capability.

Implementation belongs to the existing command and virtual-node milestones, 4a and 5a. The direct-ingestion milestone supplies the reliable upstream connection and observation evidence first. Primary references: [remote administration](https://meshtastic.org/docs/configuration/remote-admin/) and the [supported Python CLI requests](https://meshtastic.org/docs/software/python/cli/), checked December 23, 2026.

## Commands to nodes reachable only through MQTT

Commands always come from a connected physical radio, with that radio's own identity, key, and signature. BunnyUI does not create a software node on the mesh, and its MQTT subscription only observes.

A **command radio** is the connected radio that the operator selects for this purpose in a network. BunnyUI never selects one by itself. The path is:

1. The command enters the command radio's normal queue and pacing.
2. The radio transmits the packet over RF and publishes the same packet to the broker.
3. A gateway with downlink enabled receives it from the broker and transmits it near the target.
4. The reply returns through a gateway uplink and the command radio's downlink.

Each of these commands therefore uses airtime on the local mesh too, and counts against the command radio's limits and budgets.

| Part of the path | Requirement |
| --- | --- |
| Command radio | MQTT and MQTT encryption on, the same broker and root topic as the gateway, and both uplink and downlink on the channel |
| Remote gateway | Downlink on the same channel, and `Ignore MQTT` off |
| Target | `Ignore MQTT` off. On a public broker, gateways uplink a reply only when the target allows it |

| Operation | Also requires |
| --- | --- |
| Channel text | Nothing more |
| Direct message | The command radio knows the target's public key, and the gateway already knows both nodes |
| Traceroute or information request | A working reply path |
| Remote administration | The target trusts the command radio's public key as an administrator. Unsupported until hardware proves it |

BunnyUI shows which requirements are missing or unknown. It usually cannot read the settings of a remote gateway, so those stay `Unknown` until a reply arrives. Changing a radio's MQTT settings is a separate, reviewed operation.

- **Local RF downlink impact:** enabling channel downlink on a Meshtastic command radio causes firmware to rebroadcast incoming broker packets on that channel over local RF (within the broker's hop policy), not only replies to BunnyUI commands. `PKI` direct-message replies use the `PKI` topic separately. The command-radio setup review warns the operator before enabling or selecting a radio with channel downlink active on a busy shared channel, and notes dedicated-channel or zero-hop alternatives.
- **Encryption:** with MQTT encryption off, firmware 2.8.3 publishes the radio's own direct messages to the broker in readable form, and gateways drop readable administration packets. A connected radio in that state shows a warning, and this path is not offered for direct messages or administration.
- **Evidence:** a gateway does not publish packets that it received from MQTT, so the downlink leaves no trace. Only a reply from the target proves that the path worked.
- **Implicit acknowledgment:** when the radio's own packet comes back from the broker, the radio acknowledges it to itself. That counts as `Broker accepted`, never as `Completed`.
- **Public brokers:** a zero-hop policy means that a downlink reaches only the gateway's direct neighbors. Targets beyond them are reported as unreachable by policy.

If no command radio is selected, nodes heard only through MQTT are observation only, and the capability row reads `No command radio selected`.

### Radios without their own network connection

A radio attached by USB or Bluetooth can hand its MQTT traffic to its connected client. The firmware calls this the client proxy. BunnyUI supports it, because otherwise such a radio could not be a command radio:

- The proxy runs inside the owning radio's source process and is off by default for each source. Its setting names the broker that it will use.
- It uses the radio's own broker account and a separate session from the observation subscription.
- It publishes only what the radio hands over, without changes. It delivers only the topics that the firmware would subscribe to: each downlink channel, and `PKI`. The radio's own packets are delivered back too, because the firmware expects them.
- The proxy acts only as the radio's broker conduit (recording `Broker accepted` when the radio's outbound packet echoes) and does not run a second general broker ingestion pipeline. Packets that the radio accepts through the proxy enter BunnyUI from the radio with `via_mqtt = true`, so a packet also seen by the observation subscription remains one logical packet without duplicate broker receptions.
- Pausing all sending does not stop the proxy. The pause covers what people, rules, and phone apps send through BunnyUI. The proxy carries the traffic of the radio itself, which a radio with its own network connection would also keep sending. Turn off the setting of the source to stop it.
- Virtual-node clients never receive or send proxy messages, and the virtual-node configuration replay reports `proxy_to_client_enabled = false` so connected apps do not open competing broker sessions.

The protobuf `ServiceEnvelope` is the only Meshtastic MQTT format. Firmware 2.8 removed JSON, so there is no JSON adapter.

## MeshCore commands

Status, telemetry, and neighbor requests to a remote repeater or room server need a login. A login transmits and adds an entry to that repeater's access list, so it is never an automatic discovery step. Store the repeater password as a secret, and show the access-list effect before the first login.

## Acceptance scenarios

1. A rule asks for traceroutes faster than the limit. The run history shows each skipped send, its reason, and the next permitted time.
2. One message is heard by four sources. Exactly one tapback is sent.
3. A sender rotates forged IDs while sending the trigger text. Total responses stay within the source airtime budget.
4. A radio reconnects and replays its cache. No rule runs.
5. A command is published to a broker and nothing returns. The state is `Broker accepted`, then `No response`, and never `Completed`.
6. The source process is killed after dispatch. The command becomes `Outcome unknown` and is not sent again.
7. The command radio's own packet returns from the broker, and the radio acknowledges it to itself. The command stays at `Broker accepted`.
8. The command radio has MQTT encryption off. A direct message to an MQTT-only node is refused with that reason, and nothing is published.
