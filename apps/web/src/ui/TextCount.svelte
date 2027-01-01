<script lang="ts">
  import {
    byteLength,
    countWords,
    remainingBytesWords,
  } from "../shared/text-limit";

  let {
    id,
    text,
    limit,
    measure = byteLength,
    mode = "used",
  }: {
    id: string;
    text: string;
    limit: number;
    measure?: (text: string) => number;
    mode?: "used" | "remaining-bytes";
  } = $props();

  const used = $derived(
    mode === "used" ? countWords(text, limit, measure) : null,
  );
  const remaining = $derived(
    mode === "remaining-bytes" ? remainingBytesWords(text, limit) : null,
  );
</script>

<!-- The field names this line as its description, so typing does not announce every number. -->
{#if remaining}
  <p
    {id}
    class={[
      "messages-byte-count",
      {
        "is-warn": remaining.tone === "warn",
        "is-full": remaining.tone === "full",
      },
    ]}
  >
    {remaining.text}
  </p>
{:else if used}
  <p {id} class={used.tooLong ? "field-error" : "field-hint"}>{used.text}</p>
{/if}
