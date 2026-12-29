<script lang="ts">
  import { isPlainClick } from "../../shared/navigation";
  import Button from "../../ui/Button.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import NotOnMap from "./NotOnMap.svelte";
  import RadioRow from "./RadioRow.svelte";
  import type { Workspace } from "./types";

  let {
    mesh,
    data,
    frozen,
    canManage,
    canSend,
    onvisit,
  }: {
    mesh: MeshState;
    data: Workspace;
    /** The connection is lost, so nothing new arrives. */
    frozen: boolean;
    canManage: boolean;
    canSend: boolean;
    onvisit: (path: string) => void;
  } = $props();

  const state = $derived(mesh.emptyStates?.nodes ?? null);
  /** The person's own radios are known before any other one is heard. */
  const own = $derived(data.nodes.filter((node) => node.own_source_id));
  const working = $derived(
    data.sources.find((source) =>
      ["connected", "limited", "subscribed", "simulated"].includes(
        source.state,
      ),
    ),
  );
  /** Only a connected Meshtastic radio can send. */
  const canReach = $derived(
    data.sources.some(
      ({ state, protocol }) =>
        state === "connected" && protocol === "meshtastic",
    ),
  );
</script>

{#snippet connections(label: string, href = "/sources")}
  <a
    class="ui-button button-primary"
    {href}
    onclick={(event) => {
      if (!isPlainClick(event)) return;
      event.preventDefault();
      onvisit(href);
    }}
  >
    {label}
  </a>
{/snippet}

<div
  class="quiet-mesh"
  data-empty-kind={state?.kind ?? "awaiting_first_packet"}
>
  {#if state?.kind === "no_sources"}
    <h1 id="page-heading" tabindex="-1">Connect your radio</h1>
    <p>
      {canManage
        ? "BunnyUI shows what your radio hears. Connect one, and the others appear here."
        : "BunnyUI shows what a radio hears. A person with admin access can connect one."}
    </p>
    {#if canManage}{@render connections("Connect a radio", "/sources/add")}{/if}
  {:else if working}
    <h1 id="page-heading" tabindex="-1">Listening for radios</h1>
    <p>
      <bdi>{working.name}</bdi> is connected. Other radios appear here when it hears
      them. On a quiet mesh, this can take a few hours.
    </p>
    {#if canSend && canReach}
      <Button onclick={() => onvisit("/messages")}>
        Say hello to the mesh
      </Button>
    {/if}
  {:else}
    <h1 id="page-heading" tabindex="-1">No radios yet</h1>
    <p>None of your connections are working, so BunnyUI hears nothing.</p>
    {@render connections("Open Connections")}
  {/if}
  {#if own.length}
    <div id="mesh-node-list-anchor" tabindex="-1">
      <NotOnMap {mesh} />
      <ul
        class="radio-rows"
        aria-label={own.length > 1 ? "Your radios" : "Your radio"}
      >
        {#each own as node (node.id)}<RadioRow
            {node}
            look={mesh.looks.get(node.id)}
            now={data.reference_time}
            {frozen}
            onselect={(id) => mesh.select("node", id)}
          />{/each}
      </ul>
    </div>
  {/if}
</div>
