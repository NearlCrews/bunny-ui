<script lang="ts">
  import { onDestroy } from "svelte";
  import { api, errorMessage, isUnauthorized } from "../shared/api";
  import { keepFocus, pageHeading } from "../shared/focus";
  import { onRefreshRequested } from "../shared/pending-refresh";
  import type { Plugin } from "../shared/types";
  import Advanced from "../ui/Advanced.svelte";
  import Button from "../ui/Button.svelte";
  import FactGrid from "../ui/FactGrid.svelte";

  let { onexpired }: { onexpired: () => void } = $props();
  let plugins = $state.raw<Plugin[] | null>(null);
  let error = $state("");
  let loading = $state(false);
  let reading: AbortController | undefined;

  async function load(): Promise<void> {
    if (loading) return;
    const { signal } = (reading = new AbortController());
    loading = true;
    try {
      const { items } = await api.plugins(signal);
      if (signal.aborted) return;
      plugins = items;
      error = "";
    } catch (failure) {
      if (signal.aborted) return;
      if (isUnauthorized(failure)) onexpired();
      error = errorMessage(failure);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  void load();
  const stopRefreshRequests = onRefreshRequested(() => {
    void keepFocus(load, [pageHeading]);
  });
  onDestroy(() => {
    reading?.abort();
    stopRefreshRequests();
  });
</script>

<div class="page-parts page-column">
  <h1 id="page-heading" tabindex="-1">Plugins</h1>
  <p>
    Each plugin lets BunnyUI connect in one way. They come with BunnyUI, and
    there is nothing to set up here.
  </p>
  {#if error}
    <p class="field-error" role="alert">{error}</p>
    <div>
      <Button
        pending={loading}
        onclick={() => void keepFocus(load, [pageHeading])}
      >
        Try again
      </Button>
    </div>
  {/if}
  {#if plugins?.length}
    <ul class="link-rows" aria-label="Plugins">
      {#each plugins as plugin (plugin.id)}
        <li class="link-row link-row-static">
          <strong><bdi>{plugin.id}</bdi></strong>
          <span class="metadata">Version {plugin.version}</span>
        </li>
      {/each}
    </ul>
    <Advanced label="Advanced: for developers">
      <FactGrid
        facts={plugins.map((plugin) => [
          plugin.id,
          `Contract ${plugin.contract_version}. Can: ${plugin.capabilities.join(", ") || "nothing"}.`,
        ])}
      />
      <a class="text-link" href="/catalog" target="_blank" rel="noopener">
        Component catalog (opens a new window)
      </a>
    </Advanced>
  {:else if plugins}<p class="metadata">No plugins are installed.</p>
  {:else if !error}<p class="metadata" role="status">Loading…</p>{/if}
</div>
