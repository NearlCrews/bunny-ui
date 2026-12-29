<script lang="ts">
  import { onDestroy, type Snippet } from "svelte";
  import { restoreFocusToHeading } from "../shared/focus";
  import Button from "./Button.svelte";
  import Notice from "./Notice.svelte";

  let {
    title = "Permission denied",
    tone = "info",
    onrecheck,
    children,
  }: {
    title?: string;
    tone?: "info" | "error";
    /** Asks the server for the permissions again. */
    onrecheck?: () => void;
    /** What the page needs, and why. */
    children: Snippet;
  } = $props();

  // The button goes away with the notice when the permission is back.
  onDestroy(() => void restoreFocusToHeading());
</script>

<Notice {title} {tone}>
  <p>{@render children()}</p>
  {#if onrecheck}<div class="actions">
      <Button onclick={onrecheck}>Check access again</Button>
    </div>{/if}
</Notice>
