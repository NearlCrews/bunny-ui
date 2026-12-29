<script lang="ts">
  import { isPlainClick } from "../../shared/navigation";
  import type { MeshState } from "./mesh-state.svelte";
  import NotOnMap from "./NotOnMap.svelte";
  import {
    byRecency,
    clockTime,
    foundRadios,
    isListed,
    newestReception,
    radiosHeading,
    radiosSummary,
    radiosTotal,
  } from "./radio-words";
  import RadioRow from "./RadioRow.svelte";
  import RadioSearch from "./RadioSearch.svelte";
  import type { Workspace, WorkspaceNode } from "./types";

  let {
    mesh,
    data,
    frozen,
    onall,
  }: {
    mesh: MeshState;
    data: Workspace;
    /** The connection is lost, so nothing new arrives. */
    frozen: boolean;
    onall: () => void;
  } = $props();

  /** Above this, a person looks for a name instead of reading the list. */
  const SEARCH_ABOVE = 10;
  const ROWS = 5;
  const LOOK_ROWS = 3;
  let text = $state("");
  /** Rows stay where they are while a person points at them. */
  let held = $state.raw<string[] | null>(null);

  const now = $derived(data.reference_time);
  const filtered = $derived(mesh.activeFilterCount > 0);
  const radios = $derived(
    (filtered ? foundRadios(data) : data.nodes.filter(isListed)).sort(
      byRecency,
    ),
  );
  const large = $derived(radios.length > SEARCH_ABOVE);
  /** The field stays while it holds text, also when the mesh becomes small. */
  const searches = $derived(large || text.trim() !== "");
  const needsLook = (node: WorkspaceNode): boolean => mesh.looks.has(node.id);
  const looking = $derived(
    data.nodes
      .filter((node) => needsLook(node) && !node.context_only)
      .sort(byRecency),
  );
  const fresh = $derived(
    [
      ...looking.slice(0, large ? LOOK_ROWS : ROWS),
      ...radios.filter((node) => !needsLook(node)),
    ].slice(0, ROWS),
  );
  const shown = $derived.by(() => {
    if (!held) return fresh;
    const byId = new Map(data.nodes.map((node) => [node.id, node]));
    return held.flatMap((id) => byId.get(id) ?? []);
  });
  const total = $derived(filtered ? data.statistics.nodes : radiosTotal(data));
  const newest = $derived(newestReception(data));
  const groups = $derived(
    large
      ? [
          {
            id: "look",
            title:
              looking.length > LOOK_ROWS
                ? `Needs a look (${looking.length.toLocaleString("en-US")})`
                : "Needs a look",
            rows: shown.filter(needsLook),
          },
          {
            id: "recent",
            title: "Most recent",
            rows: shown.filter((node) => !needsLook(node)),
          },
        ].filter((group) => group.rows.length)
      : [{ id: "all", title: "", rows: shown }],
  );

  let pointed = false;
  let focused = false;
  function hold(): void {
    held = pointed || focused ? (held ?? fresh.map((node) => node.id)) : null;
  }
</script>

<h1 id="page-heading" tabindex="-1">{radiosHeading(data, filtered)}</h1>
<p class="metadata radio-summary">
  {frozen
    ? newest
      ? `Nothing new since ${clockTime(newest, now)}.`
      : "No new data is arriving."
    : radiosSummary(data, mesh.looks, radios)}
</p>
<NotOnMap {mesh} />
{#if searches}<RadioSearch {mesh} {data} {frozen} bind:text />{/if}
{#if !text.trim()}
  <div
    class="radio-groups"
    role="presentation"
    onpointerenter={() => {
      pointed = true;
      hold();
    }}
    onpointerleave={() => {
      pointed = false;
      hold();
    }}
    onfocusin={() => {
      focused = true;
      hold();
    }}
    onfocusout={(event) => {
      // The next row gets the focus, so the person is still in the list.
      const next = event.relatedTarget;
      if (next instanceof Node && event.currentTarget.contains(next)) return;
      focused = false;
      hold();
    }}
  >
    {#each groups as group (group.id)}
      {#if group.title}<h2>{group.title}</h2>{/if}
      <ul class="radio-rows" aria-label={group.title || "Radios"}>
        {#each group.rows as node (node.id)}<RadioRow
            {node}
            look={mesh.looks.get(node.id)}
            {now}
            {frozen}
            onselect={(id) => mesh.select("node", id)}
          />{/each}
      </ul>
    {/each}
  </div>
{/if}
<a
  class="text-link radio-all"
  href="/nodes"
  onclick={(event) => {
    if (!isPlainClick(event)) return;
    event.preventDefault();
    onall();
  }}
>
  Show all {total.toLocaleString("en-US")}
</a>
