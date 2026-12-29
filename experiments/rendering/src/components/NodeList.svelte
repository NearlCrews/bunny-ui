<script lang="ts">
  import { nodes } from "../fixtures";
  import "../styles/list.css";

  let {
    selectedId,
    onselect,
  }: { selectedId: string; onselect: (id: string) => void } = $props();
  let search = $state("");
  let page = $state(0);
  const pageSize = 40;
  const matching = $derived(
    nodes.filter((node) =>
      `${node.name} ${node.id} ${node.protocol}`
        .toLowerCase()
        .includes(search.toLowerCase()),
    ),
  );
  const pageCount = $derived(
    Math.max(1, Math.ceil(matching.length / pageSize)),
  );
  const visible = $derived(
    matching.slice(page * pageSize, (page + 1) * pageSize),
  );
</script>

<section class="node-list" id="node-list" aria-labelledby="node-list-heading">
  <div class="section-heading">
    <h2 id="node-list-heading">Observed nodes</h2>
    <span>{matching.length.toLocaleString("en-US")}</span>
  </div>
  <label for="node-search">Find a node or protocol</label>
  <input
    id="node-search"
    type="search"
    bind:value={search}
    oninput={() => {
      page = 0;
    }}
    placeholder="Field, Ridge, or an ID"
  />
  <p class="supporting">
    All records are generated fixtures. Watched nodes carry a text label.
  </p>
  <ul class="node-rows" aria-label="Synthetic node results">
    {#each visible as node (node.id)}
      <li>
        <button
          type="button"
          class={{ selected: node.id === selectedId }}
          aria-pressed={node.id === selectedId}
          onclick={() => onselect(node.id)}
          aria-label={`Select ${node.name}`}
        >
          <span
            class={[
              "protocol-marker",
              { meshcore: node.protocol === "MeshCore" },
            ]}
            aria-hidden="true"
          ></span>
          <span class="node-label">
            <strong>{node.name}</strong><span>
              {node.protocol}{node.watched ? " · Watched" : ""}
            </span>
          </span>
        </button>
      </li>
    {:else}
      <li class="supporting">
        No matching nodes. Try a different name or protocol.
      </li>
    {/each}
  </ul>
  <div class="pagination" aria-label="Node results pagination">
    <button
      type="button"
      disabled={page === 0}
      onclick={() => {
        page -= 1;
      }}
    >
      Previous
    </button>
    <span>Page {page + 1} of {pageCount}</span>
    <button
      type="button"
      disabled={page + 1 >= pageCount}
      onclick={() => {
        page += 1;
      }}
    >
      Next
    </button>
  </div>
</section>
