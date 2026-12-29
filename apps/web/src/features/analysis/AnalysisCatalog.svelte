<!-- Without a rune, Svelte would add its old mode to the first load. -->
<svelte:options runes={true} />

<script lang="ts">
  import RunItem from "./RunItem.svelte";
  import { exampleRun, exampleThread, unanswered } from "./fixtures";
  import { aliasNames } from "./labels";

  const names = aliasNames(exampleThread.aliases);
  const examples = [
    exampleRun,
    unanswered("asking"),
    unanswered("incomplete", "analysis_answer_refused"),
    unanswered("failed", "model_outcome_unknown"),
    unanswered("canceled"),
  ];
</script>

<div class="conversation">
  {#each examples as run (run.id)}
    <RunItem {run} {names} oncancel={async () => {}} />
  {/each}
</div>
