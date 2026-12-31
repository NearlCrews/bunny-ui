<script lang="ts" generics="T">
  import { onMount, type Snippet } from "svelte";
  import { withRetry } from "../shared/with-retry";
  import Button from "./Button.svelte";
  import FeatureBoundary from "./FeatureBoundary.svelte";
  import Notice from "./Notice.svelte";

  let {
    load,
    title,
    id,
    heading = false,
    onreload,
    children,
  }: {
    load: () => Promise<T>;
    title: string;
    id?: string;
    heading?: boolean;
    onreload?: () => void | Promise<void>;
    children: Snippet<[T]>;
  } = $props();
  let request = $state.raw<Promise<T> | null>(null);
  let region = $state<HTMLDivElement>();
  let placeholderHeading = $state<HTMLHeadingElement>();
  let loaded = $state<HTMLDivElement>();
  let restoreHeading = false;
  let disposed = false;

  const featureId = $derived(
    id ||
      `feature.${title
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, "-")
        .replace(/^-|-$/g, "")}`,
  );

  function preserveFocus(): void {
    if (disposed || !heading) return;
    restoreHeading =
      document.activeElement === placeholderHeading ||
      document.activeElement === region;
  }

  function begin(): void {
    request = withRetry(load).then(
      (value) => {
        preserveFocus();
        return value;
      },
      (error: unknown) => {
        preserveFocus();
        throw error;
      },
    );
  }
  onMount(() => {
    begin();
    return () => {
      disposed = true;
    };
  });
  $effect(() => {
    if (loaded && heading && restoreHeading) {
      restoreHeading = false;
      loaded.querySelector<HTMLElement>("#page-heading")?.focus();
    }
  });
</script>

{#snippet pending()}
  {#if heading}<h1
      id="page-heading"
      tabindex="-1"
      bind:this={placeholderHeading}
    >
      {title}
    </h1>{/if}
  <p class="action-status" role="status">Loading {title}…</p>
{/snippet}

<div role="region" aria-label={title} tabindex="-1" bind:this={region}>
  {#if request}
    {#await request}{@render pending()}
    {:then value}<div bind:this={loaded}>
        <FeatureBoundary
          id={featureId}
          {title}
          {heading}
          onreload={async () => {
            region?.focus();
            await onreload?.();
            if (!disposed) begin();
          }}
        >
          {@render children(value)}
        </FeatureBoundary>
      </div>
    {:catch}
      <div bind:this={loaded}>
        {#if heading}<h1 id="page-heading" tabindex="-1">{title}</h1>{/if}
        <Notice title={`${title} could not load`} tone="error">
          <p role="alert">Check the connection, and try again.</p>
          <Button
            onclick={() => {
              region?.focus();
              begin();
            }}
          >
            Try again
          </Button>
        </Notice>
      </div>
    {/await}
  {:else}{@render pending()}{/if}
</div>
