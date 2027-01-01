<script lang="ts">
  import type { Payload } from "../../shared/analysis-api";
  import { pluralize } from "../../shared/format";
  import { withLineBreaks } from "./payload";

  let { payload, label }: { payload: Payload; label: string } = $props();
</script>

<div class="payload">
  <p class="metadata">
    {label}: {pluralize(payload.bytes, "byte")}. Only line breaks are added here
    for reading, and they do not count.
  </p>
  <!-- svelte-ignore a11y_no_noninteractive_tabindex (Scrolling text requires keyboard access.) -->
  <pre
    class="code-block payload-text"
    role="region"
    aria-label={`${label}, exact text`}
    tabindex="0">{withLineBreaks(payload.text)}</pre>
</div>
