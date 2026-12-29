<script lang="ts">
  import { isMqttHop, settledLinks } from "../../../rendering/scene";
  import {
    dateTime,
    pluralize,
    signal,
    evidenceLabel,
  } from "../../../shared/format";
  import FactGrid from "../../../ui/FactGrid.svelte";
  import {
    freshnessLabel,
    linkFreshnessLimit,
    resolveNodeDisplay,
  } from "../labels";
  import type { Workspace, WorkspaceLink } from "../types";

  let {
    data,
    link,
    range,
  }: {
    data: Workspace;
    link: WorkspaceLink;
    range: Workspace["range"];
  } = $props();

  const nodesById = $derived(
    new Map(data.nodes.map((item) => [item.id, item])),
  );
  const nameOf = (id: string): string => resolveNodeDisplay(id, nodesById).name;
  /** Every report of one direction. The opened one can be outside this result. */
  const reports = (transmitter: string, receiver: string): WorkspaceLink[] => {
    const known = data.links.filter(
      (item) => item.transmitter === transmitter && item.receiver === receiver,
    );
    return link.transmitter === transmitter &&
      !known.some((item) => item.id === link.id)
      ? [link, ...known]
      : known;
  };
  const heard = $derived(
    settledLinks([
      ...reports(link.transmitter, link.receiver),
      ...reports(link.receiver, link.transmitter),
    ]).filter((item) => !isMqttHop(item)),
  );
  const directions = $derived(
    [
      { from: link.transmitter, to: link.receiver },
      { from: link.receiver, to: link.transmitter },
    ].map((ends) => {
      const items = reports(ends.from, ends.to);
      return {
        ...ends,
        items,
        heard: !items.length || items.some((item) => heard.includes(item)),
      };
    }),
  );
  /** No radio measured a hop over MQTT. */
  const measured = (item: WorkspaceLink): [string, string][] => {
    const samples = pluralize(item.sample_count, "sample");
    if (isMqttHop(item)) return [["Samples", samples]];
    return [
      ["Mean SNR", signal(item.snr_db)],
      ["Samples", `${samples}, ${item.known_signal_samples} with a signal`],
      ["Possible repeats", `${item.possibly_cached_repeats ?? 0}`],
    ];
  };
  const facts = (item: WorkspaceLink): [string, string][] => [
    ["Known from", evidenceLabel(item.evidence)],
    ["Reported by", nameOf(item.reporter)],
    [
      "Connection",
      data.sources.find((source) => source.id === item.source_id)?.name ??
        item.source_id,
    ],
    ...measured(item),
    [
      item.evidence === "reported_neighbor" ? "Last report" : "Last sample",
      dateTime(item.observed_at),
    ],
    [
      "Age",
      `${item.freshness === "unknown" ? "Unknown" : freshnessLabel(item.freshness)}. ${linkFreshnessLimit(item)}.`,
    ],
    ["Provenance", item.provenance],
  ];
</script>

<div class="radio-tool page-column">
  {#each directions as { from, to, items, heard } (from)}
    <section>
      <h2>
        {#if heard}<bdi>{nameOf(to)}</bdi> hears
          <bdi>{nameOf(from)}</bdi>{:else}<bdi>{nameOf(from)}</bdi> to
          <bdi>{nameOf(to)}</bdi>, over MQTT{/if}
      </h2>
      {#each items as item (item.id)}
        <FactGrid facts={facts(item)} />
      {:else}
        <p class="metadata">Nobody reported this direction.</p>
      {/each}
    </section>
  {/each}
  <p class="metadata">
    {dateTime(range.since)} to {dateTime(range.until)}
  </p>
</div>
