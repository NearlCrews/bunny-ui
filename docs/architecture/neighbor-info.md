# Meshtastic Neighbor Info requirements

Status: confirmed user requirement, researched December 22, 2026.

Use Meshtastic's Neighbor Info module to identify direct radio neighbors and improve the map, topology, and link statistics. Consume available reports from connected radios, reachable remote TCP sources, and MQTT without requiring management access to every reporting node.

## Evidence model

- Preserve the report owner, each reported neighbor identity, logical network, native protocol, available SNR, report time, ingestion time, source, and gateway provenance.
- Represent each reported direction separately. If A reports hearing B, model the reception direction as B to A according to the pinned firmware/schema interpretation. Do not automatically invent a reciprocal measurement or treat the link as bidirectional.
- Separate per-neighbor SNR inside the report from the SNR/RSSI of the report packet received by a local source or remote gateway. They describe different receptions.
- Do not require an RSSI field where Neighbor Info only supplies SNR. Treat absent signal data as unknown and preserve valid zero values, with the exceptions in the next two points.
- Ignore the firmware's placeholder entry: a single neighbor with ID 0 and SNR 0.
- The firmware can list a node that arrived through MQTT as a neighbor, with an SNR of 0 dB. A 0 dB entry from a reporter with MQTT downlink enabled, or of unknown downlink status, is shown with that caveat. It does not create an RF edge without other evidence.
- Treat an entry as "heard at some time before this report". Over-the-air entries carry no receive time, and the firmware keeps an entry for twice the neighbor's broadcast interval, which is 12 hours at the default. Label it `Reported at`, never `Measured at`.
- Every logical report updates `Last reported at` and report history so a steady fixed link with constant quantized SNR does not turn stale. Within the reporter's cache horizon (`2 * interval`, or 12 hours when unknown), mark consecutive identical SNR values from one reporter as a `possibly cached repeat` rather than counting them as independent statistical trials.
- Keep reported direct neighbors distinguishable from directly measured local RF receptions, reported traceroute hops, and inferred relationships.
- Deduplicate delivery of the same report through several sources while preserving those delivery observations. Do not count them as independent link-strength samples.
- Retain time-windowed link history. A later report omitting a neighbor, missing reports, an incomplete neighbor list, and confirmed link loss are different evidence states. A report becomes stale after 13 hours by default, or after twice the reporter's declared interval plus 1 hour when that interval is known.
- Keep unknown neighbor identities and nodes without positions visible in topology, lists, and the API. Do not manufacture geographic coordinates.

## Collection and capabilities

The official documentation describes Neighbor Info as reports about zero-hop neighbors and their SNR. Reports can reach a connected application and MQTT, with LoRa broadcasting controlled separately. This supports the owner's remote MQTT topology requirement without requiring a traceroute for every edge.

The documentation currently gives a minimum periodic interval of four hours and a default of six hours. Request/reply behavior and limits depend on firmware. The current development source also includes response throttling. Verify deployed firmware and supported requests before choosing collection cadence; a general-purpose scheduler must not blindly poll every node at a short interval.

Enabling the module and transmitting its reports over LoRa are separate settings. Current documentation restricts LoRa transmission on the default public primary channel. The application must explain actual capability and configuration state rather than silently changing channels or assuming broadcasting is available.

Prefer passive consumption of available reports. Any enabled-module changes or targeted requests use the normal, authorized command path and automation policy. Planning this integration does not enable or reconfigure the current radios.

## UI and API

- Add an optional direct-neighbor overlay to the geographic map and a corresponding evidence filter in topology.
- Let the user inspect a link's reporting node, direction, SNR samples, sample window, age, source, and evidence type.
- Show independently reported evidence in each direction without averaging away asymmetry or incompatible radio settings.
- Expose raw reports, normalized relationships, history, freshness, and supported requests through the versioned API.
- Allow rule conditions for new neighbor evidence, stale reports, and link-quality changes, with hysteresis/cooldowns and explicit evidence requirements.
- Keep topology collection independent of whether the node can be administered.

## Acceptance scenarios

1. A reports B as a neighbor with an SNR value; the UI/API retain A as the reporting receiver and the reported signal, even when the outer report arrived through another gateway.
2. The same report arrives over TCP and MQTT; one logical report supplies link evidence, with both reception/delivery paths available for inspection.
3. A report has no location, no signal field, or zero SNR; topology remains usable and does not invent or drop measurements.
4. Reports become stale or a later list omits B; the interface explains the historical evidence instead of immediately asserting a confirmed disconnected link.
5. A reporter with MQTT downlink lists a neighbor at 0 dB; the entry keeps its caveat and creates no RF edge by itself.
6. Module configuration or a requested report is unsupported; the command/API/rule result explains it, while existing passive observations remain visible.

## Primary sources

- [Meshtastic Neighbor Info module documentation](https://meshtastic.org/docs/configuration/module/neighbor-info/)
- [Current firmware NeighborInfoModule source](https://github.com/meshtastic/firmware/blob/develop/src/modules/NeighborInfoModule.cpp), reviewed through Context7. Development-source behavior is not proof of a deployed radio's version or configuration.
