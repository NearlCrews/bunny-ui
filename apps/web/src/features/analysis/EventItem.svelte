<script lang="ts">
  import type { ChangeEvent } from "../../shared/analysis-api";
  import { dateTime } from "../../shared/format";
  import type { Units } from "../../shared/units";
  import { eventText, type Names, subjectNotes } from "./labels";

  let {
    event,
    names,
    units,
  }: {
    event: ChangeEvent;
    names: Names;
    /** Metric, as in an answer, unless the page has no answer. */
    units?: Units;
  } = $props();
</script>

<p>{eventText(event, names, units)}</p>
<p class="metadata">
  {dateTime(event.at)}{event.until ? ` to ${dateTime(event.until)}` : ""}
</p>
{#each subjectNotes(event.subject, names) as note (note)}<p class="metadata">
    {note}
  </p>{/each}
