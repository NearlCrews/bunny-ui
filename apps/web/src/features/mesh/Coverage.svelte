<script lang="ts">
  import {
    dateTime,
    formatDuration,
    connectionLabel,
  } from "../../shared/format";
  import {
    coverageStateLabel,
    sourceStateLabel,
  } from "../../shared/record-labels";
  import type { Workspace } from "./types";

  let { data }: { data: Workspace } = $props();
  const sources = $derived(
    new Map(data.sources.map((item) => [item.id, item])),
  );
  const limits = $derived(data.freshness_thresholds);
</script>

<!-- How complete the numbers of this page are, and how old counts as old. -->
<section class="mesh-coverage" aria-labelledby="mesh-coverage-heading">
  <h2 id="mesh-coverage-heading">When BunnyUI was listening</h2>
  <ul>
    {#each data.coverage as item, index (`${item.source_id}:${item.since}:${index}`)}
      {const source = $derived(sources.get(item.source_id))}
      <li>
        <strong><bdi>{source?.name ?? item.source_id}</bdi></strong>:
        {coverageStateLabel(item.state)}
        <span class="metadata">
          {item.note}
          {dateTime(item.since)} to {dateTime(item.until)}.
          {source
            ? `${connectionLabel(source.connection)}, now ${sourceStateLabel(source.state).toLowerCase()}.`
            : "Its state is unknown."}
        </span>
      </li>
    {:else}
      <li>No coverage was recorded for this time.</li>
    {/each}
  </ul>
  {#each data.limitations as limitation (limitation)}
    <p class="metadata">{limitation}</p>
  {/each}
  <p class="metadata">
    Counted at {dateTime(data.reference_time)}. BunnyUI calls data old after
    these times: {formatDuration(limits.node_seconds)} for a radio, {formatDuration(
      limits.position_seconds,
    )}
    for a position, {formatDuration(limits.reported_neighbor_seconds)} for a report
    of neighbors, {formatDuration(limits.traceroute_seconds)} for a route, and {formatDuration(
      limits.local_reception_seconds,
    )}
    for what your own radio heard. A radio that reports its neighbors at an interval
    sets its own limit.
  </p>
</section>
