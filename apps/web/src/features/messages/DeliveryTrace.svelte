<script lang="ts">
  import { clockTime } from "../../shared/format";
  import type { TraceStep } from "./delivery-trace";

  let { steps }: { steps: readonly TraceStep[] } = $props();
</script>

<ol class="delivery-trace">
  {#each steps as step, index (index)}
    <li class={["delivery-trace-step", step.tone ? `is-${step.tone}` : ""]}>
      <div class="delivery-trace-head">
        <strong>{step.title}</strong>
        {#if step.at}
          <time class="metadata" datetime={step.at}>
            {clockTime(step.at)}
          </time>
        {/if}
      </div>
      {#if step.detail}
        <p class="metadata">{step.detail}</p>
      {/if}
      {#if step.code}
        <p class="delivery-trace-code">
          <code>code: {step.code}</code>
        </p>
      {/if}
    </li>
  {/each}
</ol>
