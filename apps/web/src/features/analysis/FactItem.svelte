<script lang="ts">
  import type { Snippet } from "svelte";
  import type { Fact } from "../../shared/analysis-api";
  import type { Units } from "../../shared/units";
  import {
    amount,
    factValue,
    metricLabel,
    type Names,
    originNotes,
    sampleNote,
    subjectLabel,
    subjectNotes,
  } from "./labels";
  import { period } from "./scope";

  let {
    fact,
    parents = [],
    earlier,
    asked,
    names,
    units,
    actions,
  }: {
    fact: Fact;
    /** The values that this one was calculated from. */
    parents?: Fact[];
    /** The same value for the period before. */
    earlier?: Fact;
    /** The period of the question. Another period is always shown. */
    asked: Fact["window"];
    names: Names;
    /** Metric, as in an answer, unless the page has no answer. */
    units?: Units;
    actions?: Snippet;
  } = $props();
  const other = $derived(
    fact.window.since !== asked.since || fact.window.until !== asked.until,
  );
</script>

<div class="fact">
  <p class="fact-head">
    <span>
      {metricLabel(fact.metric)}
      <span class="metadata">
        <bdi>{subjectLabel(fact.subject, names)}</bdi>{fact.slot
          ? `, ${fact.slot}`
          : ""}
      </span>
    </span>
    <strong class="fact-value">{factValue(fact, units)}</strong>
  </p>
  {#if parents.length === 2 && parents[0] && parents[1]}
    <p class="metadata">
      From {factValue(parents[0], units)} ({sampleNote(parents[0])}) to {factValue(
        parents[1],
        units,
      )} ({sampleNote(parents[1])})
    </p>
  {:else}
    <p class="metadata">
      {sampleNote(fact)}{fact.spread
        ? `, middle half ${amount(fact.spread[0], fact.unit, { units })} to ${amount(fact.spread[1], fact.unit, { units })}`
        : ""}
    </p>
    {#if earlier}<p class="metadata">
        Before: {factValue(earlier, units)} ({sampleNote(earlier)}), {period(
          earlier.window,
        )}
      </p>
    {:else if other}<p class="metadata">Only {period(fact.window)}</p>{/if}
  {/if}
  <details>
    <summary
      aria-label={`How this was calculated: ${metricLabel(fact.metric)}`}
    >
      How this was calculated
    </summary>
    <p>{fact.derivation}</p>
    <p class="metadata">{period(fact.window)}, exclusive</p>
    {#each [...subjectNotes(fact.subject, names), ...(fact.weather ? originNotes(fact.weather) : [])] as note (note)}<p
        class="metadata"
      >
        {note}
      </p>{/each}
  </details>
  {@render actions?.()}
</div>
