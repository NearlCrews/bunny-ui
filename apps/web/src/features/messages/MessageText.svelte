<script lang="ts">
  import { textParts, useNames } from "./mentions";

  let {
    text,
    terms = [],
    network,
  }: {
    text: string;
    /** What a search looked for. */
    terms?: readonly string[];
    /** Necessary only outside of a conversation. */
    network?: string | undefined;
  } = $props();

  const names = useNames();
  const parts = $derived(textParts(text, names(network), terms));
</script>

{#each parts as part, index (index)}{#if part.hit}<mark class="messages-hit">
      <bdi>{part.text}</bdi>
    </mark>{:else if part.mention}<bdi class="messages-mention">
      {part.text}
    </bdi>{:else}{part.text}{/if}{/each}
