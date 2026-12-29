<script lang="ts">
  import type { Snippet } from "svelte";
  import { dateTime, packetTypeLabel, timeZoneName } from "../../shared/format";
  import TableRegion from "../../ui/TableRegion.svelte";
  import Coverage from "./Coverage.svelte";
  import EmptyState from "./EmptyState.svelte";
  import { resolveNodeDisplay } from "./labels";
  import MapOptions from "./MapOptions.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import { clockTime, shortAgo } from "./radio-words";
  import StableRows from "./StableRows.svelte";
  import { barSentence, coverageLabel, trafficSentence } from "./timeline";
  import type { Traffic, Workspace } from "./types";

  let {
    mesh,
    data,
    frozen,
    children,
  }: {
    mesh: MeshState;
    data: Workspace;
    frozen: boolean;
    children: Snippet;
  } = $props();

  let open = $state(false);
  const now = $derived(data.reference_time);
  const clock = $derived((at: string): string => clockTime(at, now));
  const nodes = $derived(new Map(data.nodes.map((node) => [node.id, node])));
  const buckets = $derived(
    data.timeline.map((bucket) => ({
      ...bucket,
      coverage: coverageLabel(bucket, data.coverage),
    })),
  );
  const most = $derived(
    Math.max(1, ...buckets.map((bucket) => bucket.logical_packets)),
  );
  const known = (coverage: string): boolean => coverage === "No gap recorded";
  const ticks = $derived(
    [
      data.range.since,
      buckets[Math.floor(buckets.length / 2)]?.since,
      data.range.until,
    ].flatMap((at) => (at ? clock(at) : [])),
  );
  const totals = $derived([
    ["Radios", "nodes", data.statistics.nodes],
    ["Packets", "packets", data.statistics.logical_packets],
    ["Receptions", "receptions", data.statistics.receptions],
    ["Link samples", "links", data.statistics.link_samples],
  ] as const);

  function ends(packet: Traffic): string {
    const from = resolveNodeDisplay(packet.sender, nodes, "sender").name;
    const to = resolveNodeDisplay(packet.destination, nodes, "destination");
    // A packet without a destination in its record is not one for everyone.
    if (!packet.destination?.trim()) return `${from}, destination unknown`;
    return `${from} to ${to.isBroadcast ? "everyone" : to.name}`;
  }
</script>

{#if data.bounds.total_traffic}
  <p class="metadata">{trafficSentence(data, clock)}</p>
  <figure class="mesh-timeline" data-testid="mesh-traffic-chart">
    <div
      class="mesh-timeline-plot"
      role="img"
      aria-label="Packets over time. The exact values are in the last section."
    >
      {#each buckets as bucket (bucket.since)}
        <span
          class={{ "mesh-chart-gap": !known(bucket.coverage) }}
          title={`${clock(bucket.since)}: ${bucket.logical_packets}`}
        >
          <span style:block-size={`${(bucket.logical_packets / most) * 100}%`}
          ></span>
        </span>
      {/each}
    </div>
    <div class="mesh-timeline-ticks">
      {#each ticks as tick, index (index)}<span>{tick}</span>{/each}
    </div>
    <figcaption class="metadata">
      {barSentence(data.timeline)} Times are in {timeZoneName(
        data.range.until,
      )}.
    </figcaption>
  </figure>
  {#if buckets.some((bucket) => !known(bucket.coverage))}<p class="metadata">
      Stripes mark the times when BunnyUI did not hear everything.
    </p>{/if}
  {#if data.top_senders.length}
    <h2>Who sent the most</h2>
    <ul class="radio-rows">
      {#each data.top_senders as { sender: id, logical_packets } (id)}
        {const sender = $derived(resolveNodeDisplay(id, nodes, "sender"))}
        <li>
          <button
            type="button"
            class="radio-row"
            disabled={!sender.knownNode}
            onclick={() => mesh.select("node", id)}
          >
            <strong><bdi>{sender.name}</bdi></strong>
            <span class="radio-row-value">
              {logical_packets.toLocaleString("en-US")}
            </span>
          </button>
        </li>
      {/each}
    </ul>
  {/if}
{:else}
  <EmptyState
    empty={mesh.emptyStates?.traffic ?? null}
    paused={mesh.paused}
    onclear={mesh.clearFilters}
  />
{/if}
<MapOptions {mesh} label="Filters, single packets, and exact values" bind:open>
  {@render children()}
  {#if open}
    <section class="mesh-traffic" aria-labelledby="mesh-traffic-heading">
      <h2 id="mesh-traffic-heading">Single packets</h2>
      <StableRows
        items={data.traffic}
        contextKey={mesh.dataContextKey}
        noun="packet"
        step={20}
      >
        {#snippet children(rows)}
          <ul class="radio-rows">
            {#each rows as packet (packet.id)}
              <li>
                <button
                  type="button"
                  class="radio-row"
                  data-packet-id={packet.id}
                  onclick={() => mesh.select("packet", packet.id)}
                >
                  <strong>{packetTypeLabel(packet.packet_type)}</strong>
                  <span class="metadata">
                    <bdi>{ends(packet)}</bdi>{packet.counts_as_traffic
                      ? ""
                      : ", not counted"}
                  </span>
                  <span class="radio-row-value">
                    {(frozen ? clockTime : shortAgo)(packet.received_at, now)}
                  </span>
                </button>
              </li>
            {/each}
          </ul>
        {/snippet}
      </StableRows>
      {#if data.bounds.traffic_truncated}<p class="metadata">
          These are the latest {data.traffic.length.toLocaleString("en-US")} of
          {data.bounds.total_traffic.toLocaleString("en-US")} packets. A shorter time
          shows others.
        </p>{/if}
    </section>
    <h2>Exact values</h2>
    <dl class="mesh-statistics">
      {#each totals as [label, id, value] (id)}<div>
          <dt>{label}</dt>
          <dd data-testid={`mesh-stat-${id}`}>
            {value.toLocaleString("en-US")}
          </dd>
        </div>{/each}
    </dl>
    <p class="metadata">
      One packet can have several receptions. Copies and replays are left out.
    </p>
    <TableRegion label="Packets over time">
      <table>
        <thead>
          <tr>
            <th scope="col">From</th>
            <th scope="col" class="numeric">Packets</th>
            <th scope="col" class="numeric">Receptions</th>
            <th scope="col" class="numeric">Left out</th>
            <th scope="col">Coverage</th>
          </tr>
        </thead>
        <tbody>
          {#each buckets as bucket (bucket.since)}
            <tr>
              <td>{dateTime(bucket.since)}</td>
              <td class="numeric">{bucket.logical_packets}</td>
              <td class="numeric">{bucket.receptions}</td>
              <td class="numeric">{bucket.excluded_observations}</td>
              <td>{bucket.coverage}</td>
            </tr>
          {/each}
        </tbody>
      </table>
    </TableRegion>
    <Coverage {data} />
  {/if}
</MapOptions>
