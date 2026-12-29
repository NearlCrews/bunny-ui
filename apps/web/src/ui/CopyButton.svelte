<script lang="ts">
  import type { Snippet } from "svelte";
  import Button from "./Button.svelte";

  let {
    text,
    what,
    children,
  }: {
    text: string;
    /** Names the copied text in the message, such as "Address". */
    what: string;
    children: Snippet;
  } = $props();
  let copied = $state("");

  async function copy(): Promise<void> {
    try {
      await navigator.clipboard.writeText(text);
      copied = `${what} copied.`;
    } catch {
      copied = `${what} not copied. Select it instead.`;
    }
  }
</script>

<Button onclick={() => void copy()}>{@render children()}</Button>
<span class="metadata" role="status">{copied}</span>
