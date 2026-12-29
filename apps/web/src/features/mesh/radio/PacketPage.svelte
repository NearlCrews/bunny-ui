<script lang="ts">
  import {
    dateTime,
    pluralize,
    protocolName,
    signal,
    connectionLabel,
    evidenceLabel,
  } from "../../../shared/format";
  import {
    authenticityLabel,
    decodeStateLabel,
    ingestClassLabel,
  } from "../../../shared/record-labels";
  import Advanced from "../../../ui/Advanced.svelte";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import FactRows from "../../../ui/FactRows.svelte";
  import { resolveNodeDisplay } from "../labels";
  import { whenWords } from "../radio-words";
  import type { Traffic, Workspace } from "../types";

  let {
    data,
    packet,
    frozen,
  }: { data: Workspace; packet: Traffic; frozen: boolean } = $props();

  let advanced = $state(false);
  const nodesById = $derived(
    new Map(data.nodes.map((item) => [item.id, item])),
  );
  const nameOf = (id: string): string => resolveNodeDisplay(id, nodesById).name;
  const sourceName = (id: string): string =>
    data.sources.find((item) => item.id === id)?.name ?? id;
  const target = $derived(
    resolveNodeDisplay(packet.destination, nodesById, "destination"),
  );
  const facts = $derived([
    {
      name: "From",
      value: resolveNodeDisplay(packet.sender, nodesById, "sender").isUnresolved
        ? "Unknown"
        : nameOf(packet.sender),
    },
    {
      name: "To",
      value: target.isBroadcast
        ? "Everyone"
        : target.isUnresolved
          ? "Unknown"
          : target.name,
    },
    {
      name: "Heard",
      value: whenWords(packet.received_at, data.reference_time, frozen),
      title: dateTime(packet.received_at),
    },
  ]);
  const exact = $derived<[string, string][]>([
    ["Packet type", packet.packet_type],
    [
      "Packet ID",
      packet.packet_id === null ? "Unknown" : `${packet.packet_id}`,
    ],
    ["Type of radio", protocolName(packet.protocol)],
    [
      packet.counts_as_traffic ? "Last counted" : "Last copy",
      dateTime(packet.received_at),
    ],
    ["Copies", `${packet.observation_count}`],
    ["Counted", `${packet.reception_count}`],
    ["Not counted", `${packet.excluded_observation_count}`],
    ["Provenance", packet.provenance],
    ["Mesh", packet.network_id],
    ["BunnyUI ID", packet.id],
  ]);
  const receptionFacts = (
    item: Traffic["receptions"][number],
  ): [string, string][] => [
    ["Heard by", item.receiver ? nameOf(item.receiver) : "Unknown"],
    ["Time", dateTime(item.received_at)],
    [
      "Connection",
      `${connectionLabel(item.connection)}, ${ingestClassLabel(item.ingest_class)}`,
    ],
    ["Signal", signal(item.snr_db)],
    ["RSSI", item.rssi_dbm === null ? "Not reported" : `${item.rssi_dbm} dBm`],
    ["Decryption", decodeStateLabel(item.decode_state)],
    ["Sender checked", authenticityLabel(item.authenticity)],
    ["Known from", evidenceLabel(item.evidence)],
    ["Came over MQTT", item.via_mqtt ? "Yes" : "No sign of it"],
    ["Counted as traffic", item.counts_as_traffic ? "Yes" : "No"],
  ];
</script>

<FactRows {facts} />
{#if !packet.counts_as_traffic}<p class="metadata">
    This is a copy or a stored packet, so BunnyUI does not count it as traffic.
  </p>{/if}
<Advanced label="Advanced packet details" bind:open={advanced}>
  {#if advanced}
    <FactGrid facts={exact} />
    {#each packet.receptions as reception (reception.id)}
      <section>
        <h2><bdi>{sourceName(reception.source_id)}</bdi></h2>
        <FactGrid facts={receptionFacts(reception)} />
      </section>
    {/each}
    {#if packet.receptions_truncated}<p class="metadata">
        This list ends after {pluralize(
          packet.receptions.length,
          "copy",
          "copies",
        )}. The counts above cover all of them.
      </p>{/if}
    <p class="metadata">
      The signal belongs to the radio that heard the packet. It says nothing
      about the original sender. The text of a message is not shown here.
    </p>
  {/if}
</Advanced>
