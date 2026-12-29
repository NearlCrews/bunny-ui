<script lang="ts">
  import { untrack } from "svelte";
  import { errorMessage } from "../../shared/api";
  import { directSourcesApi } from "../../shared/direct-sources-api";
  import { keepFocus, pageHeading } from "../../shared/focus";
  import { meshcoreSourcesApi } from "../../shared/meshcore-sources-api";
  import { sourcesApi } from "../../shared/sources-api";
  import type { Snapshot } from "../../shared/types";
  import Advanced from "../../ui/Advanced.svelte";
  import Button from "../../ui/Button.svelte";
  import LinkRow from "../../ui/LinkRow.svelte";
  import {
    ADD,
    capitalized,
    condition,
    CONDITIONS,
    wayOf,
    WAYS,
  } from "./words";

  let {
    snapshot,
    canManage,
    onnavigate,
  }: {
    snapshot: Snapshot | null;
    canManage: boolean;
    onnavigate: (event: MouseEvent, href: string) => void;
  } = $props();

  interface Item {
    id: string;
    name: string;
    how: string;
    state: string | undefined;
  }

  /** What an administrator can see beyond the live state. */
  let saved = $state.raw<Item[]>([]);
  let error = $state("");
  let loading = $state(true);
  let complete = $state(false);
  let reading: AbortController | undefined;

  async function load(): Promise<void> {
    if (!canManage) return;
    reading?.abort();
    const { signal } = (reading = new AbortController());
    loading = true;
    error = "";
    try {
      const [direct, internet, meshcore] = await Promise.all([
        directSourcesApi.sources(signal),
        sourcesApi.sources(signal),
        meshcoreSourcesApi.sources(signal),
      ]);
      if (signal.aborted || !canManage) return;
      const state = (source: {
        settings: { enabled?: boolean };
        health?: { state?: string };
      }): string | undefined =>
        source.settings.enabled ? source.health?.state : "disabled";
      saved = [
        ...[...direct, ...meshcore].map((source) => ({
          id: source.id,
          name: source.settings.name,
          how: WAYS[wayOf(source.settings.transport)].on,
          state: state(source),
        })),
        ...internet.map((source) => ({
          id: source.id,
          name: source.settings.name,
          how: "MQTT server",
          state: state(source),
        })),
      ];
      complete = true;
    } catch (failure: unknown) {
      if (!signal.aborted && canManage) error = errorMessage(failure);
    } finally {
      if (!signal.aborted) loading = false;
    }
  }

  $effect(() => {
    if (canManage) untrack(() => void load());
    else {
      saved = [];
      complete = loading = false;
      error = "";
    }
    return () => reading?.abort();
  });

  const items = $derived.by(() => {
    const live = new Map(snapshot?.sources.map((item) => [item.id, item]));
    const known = (canManage ? saved : []).map((item) => ({
      ...item,
      state: live.get(item.id)?.state ?? item.state,
    }));
    const ids = new Set(known.map(({ id }) => id));
    const others = [...live.values()]
      // The live state of a deleted connection can arrive late.
      .filter(({ id, state }) =>
        complete && canManage
          ? !ids.has(id) && state === "simulated"
          : !ids.has(id),
      )
      .map(({ id, name, state }) => ({ id, name, how: "", state }));
    return [...known, ...others];
  });

  function describe({ how, state }: Item): string {
    if (state === "simulated") return "Fictional data";
    const now = CONDITIONS[condition(state)];
    return capitalized(how ? `${how}, ${now}` : now);
  }
</script>

<div class="page-column connection-step">
  <h1 id="page-heading" tabindex="-1">Connections</h1>
  <p>The radios and MQTT servers that BunnyUI reads.</p>
  {#if items.length}
    <ul class="link-rows" aria-label="Connections">
      {#each items as item (item.id)}
        <LinkRow
          title={item.name}
          detail={describe(item)}
          href={`/sources/settings/${item.id}`}
          {onnavigate}
        />
      {/each}
    </ul>
  {:else if !loading && !error}
    <p>Nothing is connected yet.</p>
  {/if}
  {#if snapshot?.bounds?.sources_truncated}<p class="metadata">
      BunnyUI shows the state of {snapshot.sources.length} of {snapshot.bounds
        .total_sources} connections here.
    </p>{/if}
  <p class="field-error" role="alert">{error}</p>
  {#if error}<Button onclick={() => void keepFocus(load, [pageHeading])}>
      Try again
    </Button>{/if}
  {#if canManage}
    <div class="actions">
      <a
        class="ui-button button-primary"
        href={ADD}
        onclick={(event) => onnavigate(event, ADD)}
      >
        Add a connection
      </a>
    </div>
    <Advanced label="Advanced: set up by hand">
      <ul class="link-rows" aria-label="Advanced">
        <LinkRow
          title="Set up by hand"
          detail="MeshCore radios, any address, your own MQTT server, and channel passwords"
          href="/sources/settings"
          {onnavigate}
        />
      </ul>
    </Advanced>
  {/if}
</div>
