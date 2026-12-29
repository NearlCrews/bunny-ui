<script lang="ts">
  import { onDestroy, type Snippet } from "svelte";
  import Button from "./Button.svelte";
  import Notice from "./Notice.svelte";

  let {
    id,
    title,
    heading = false,
    onreload,
    onerror,
    children,
  }: {
    id: string;
    title: string;
    heading?: boolean;
    onreload?: () => void | Promise<void>;
    onerror?: (error: unknown) => void;
    children: Snippet;
  } = $props();
  let retryCount = $state(0);
  let reloading = $state(false);
  let destroyed = false;

  onDestroy(() => {
    destroyed = true;
  });

  function handleError(error: unknown): void {
    onerror?.(error);
  }

  async function reload(reset: () => void): Promise<void> {
    if (reloading) return;
    reloading = true;
    retryCount += 1;
    try {
      await onreload?.();
    } catch {
      /* Keep reload hook failures contained to this panel boundary. */
    } finally {
      if (!destroyed) reloading = false;
    }
    if (!destroyed) reset();
  }
</script>

<svelte:boundary onerror={handleError}>
  {@render children()}
  {#snippet failed(_error, reset)}
    <section
      class="feature-boundary-fallback panel"
      aria-label={`${title}, not shown`}
      data-feature-boundary={id}
      data-boundary-state="failed"
    >
      {#if heading}<h1 id="page-heading" tabindex="-1">{title}</h1>{/if}
      <Notice title={`${title} could not be shown`} tone="error">
        <p role="alert">
          {#if retryCount > 0}
            It still cannot be shown. The other pages still work.
          {:else}
            Try again. The other pages still work.
          {/if}
        </p>
        <div class="actions">
          <Button
            pending={reloading}
            onclick={() => {
              void reload(reset);
            }}
          >
            {reloading ? "Trying again…" : "Try again"}
          </Button>
        </div>
      </Notice>
    </section>
  {/snippet}
</svelte:boundary>
