<script lang="ts">
  import type { SourceCoverage } from "../../shared/analysis-api";
  import { amount, collected, type Names } from "./labels";
  import { period } from "./scope";

  let {
    window,
    coverage,
    names,
  }: {
    window: { since: string; until: string };
    coverage: readonly SourceCoverage[];
    names: Names;
  } = $props();

  const notes = (item: SourceCoverage): string[] =>
    [
      item.limited_seconds &&
        `limited for ${amount(item.limited_seconds / 3600, "h")}`,
      item.gap_seconds &&
        `not collecting for ${amount(item.gap_seconds / 3600, "h")}`,
      item.unknown_seconds &&
        `state unknown for ${amount(item.unknown_seconds / 3600, "h")}`,
      item.dropped && `${amount(item.dropped, "count")} observations lost`,
    ].filter((note): note is string => Boolean(note));
</script>

<section aria-label={`Collection of each connection, ${period(window)}`}>
  <h3>Collection of each connection</h3>
  <p class="metadata">{period(window)}</p>
  <ul class="analysis-rows">
    {#each coverage as item (item.source_id)}
      <li class="fact">
        <p class="fact-head">
          <bdi>{names(item.source_id)}</bdi>
          <strong class="fact-value">{collected(item)}</strong>
        </p>
        {#if notes(item).length}<p class="metadata">
            {notes(item).join(", ")}
          </p>{/if}
      </li>
    {/each}
  </ul>
</section>
