<script lang="ts">
  import ChoiceGroup from "../../ui/ChoiceGroup.svelte";
  import type { MeshState } from "./mesh-state.svelte";
  import { byRecency, foundRadios, isListed } from "./radio-words";
  import RadioRow from "./RadioRow.svelte";
  import RadioSearch from "./RadioSearch.svelte";
  import StableRows from "./StableRows.svelte";
  import type { Workspace, WorkspaceNode } from "./types";

  let {
    mesh,
    data,
    frozen,
  }: {
    mesh: MeshState;
    data: Workspace;
    frozen: boolean;
  } = $props();

  let text = $state("");
  let show = $state<"all" | "watched" | "look">("all");
  const now = $derived(data.reference_time);
  const own = $derived(foundRadios(data).filter((node) => node.own_source_id));
  const radios = $derived(
    foundRadios(data)
      .filter((node) =>
        show === "all"
          ? isListed(node)
          : show === "watched"
            ? node.watched
            : mesh.looks.has(node.id),
      )
      .sort(byRecency),
  );
</script>

{#snippet radioRows(nodes: readonly WorkspaceNode[], label: string)}
  <ul class="radio-rows" aria-label={label}>
    {#each nodes as node (node.id)}<RadioRow
        {node}
        look={mesh.looks.get(node.id)}
        {now}
        {frozen}
        onselect={(target) => mesh.select("node", target)}
      />{/each}
  </ul>
{/snippet}

<RadioSearch {mesh} {data} {frozen} bind:text />
{#if !text.trim()}
  <ChoiceGroup
    legend="List"
    options={[
      {
        value: "all",
        label: `Every radio (${data.statistics.nodes.toLocaleString("en-US")})`,
      },
      { value: "watched", label: "The radios I watch" },
      {
        value: "look",
        label: "Radios that need a look",
        hint: "Low battery, gone quiet, or an alert",
      },
    ]}
    value={show}
    onchange={(next) => (show = next)}
  />
  {#if own.length && show === "all"}
    <h2>{own.length === 1 ? "Your radio" : "Your radios"}</h2>
    {@render radioRows(own, "Your radios")}
  {/if}
  <h2>Most recent first</h2>
  <StableRows
    items={radios}
    contextKey={`${mesh.dataContextKey}|${show}`}
    noun="radio"
    changed="Some radios were heard again."
  >
    {#snippet children(rows)}
      {#if rows.length}
        {@render radioRows(rows, "Radios")}
      {:else}
        <p class="metadata">
          {show === "watched"
            ? mesh.activeFilterCount
              ? "None of the radios that you watch match the filters."
              : "You do not watch any radios yet. Open a radio and choose Watch."
            : show === "look"
              ? "No radios need a look."
              : "No radios were heard in this time."}
        </p>
      {/if}
    {/snippet}
  </StableRows>
  {#if data.bounds.nodes_truncated}
    <p class="metadata">
      The list is not complete. The search above finds every radio.
    </p>
  {/if}
{/if}
