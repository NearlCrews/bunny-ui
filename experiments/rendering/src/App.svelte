<script lang="ts">
  import Evidence from "./components/Evidence.svelte";
  import NodeList from "./components/NodeList.svelte";
  import RendererSurface from "./components/RendererSurface.svelte";
  import { frozenAt, links, nodes } from "./fixtures";
  import type { View } from "./renderers/contracts";
  import "./styles/workspace.css";

  let view = $state<View>("Map");
  let selectedId = $state(nodes[0]?.id ?? "");
  let showAllLinks = $state(false);

  function selectNode(id: string): void {
    selectedId = id;
  }
</script>

<svelte:head>
  <meta
    name="description"
    content="Isolated BunnyUI map and topology compatibility experiment using synthetic data only."
  />
</svelte:head>

<a class="skip-link" href="#main">Skip to content</a>
<a class="skip-link" href="#node-list">Skip to node list</a>
<header class="app-header">
  <div class="brand">
    <span class="brand-mark" aria-hidden="true">⌘</span><strong>
      BunnyUI
    </strong><span class="supporting">Rendering compatibility</span>
  </div>
  <span class="fixture-badge">Frozen synthetic fixture</span>
</header>

<main id="main" tabindex="-1">
  <div class="workspace-heading">
    <div>
      <span class="eyebrow">Milestone 0 · Isolated experiment</span>
      <h1>The observed mesh</h1>
      <p>
        {nodes.length.toLocaleString("en-US")} nodes · {links.length.toLocaleString(
          "en-US",
        )} directional links · Frozen at
        <time datetime={frozenAt}>December 23, 2026, 00:00 UTC</time>
      </p>
    </div>
    <fieldset class="view-switch">
      <legend class="sr-only">
        Visualization view
      </legend>{#each ["Map", "Topology"] as mode (mode)}<label
          class={{ active: view === mode }}
        >
          <input
            type="radio"
            name="view"
            value={mode}
            checked={view === mode}
            onchange={() => {
              view = mode as View;
            }}
          />{mode}
        </label>{/each}
    </fieldset>
  </div>
  <div class="workspace-toolbar">
    <div class="legend">
      <span>
        <i class="protocol-marker" aria-hidden="true"></i>Meshtastic
      </span><span>
        <i class="protocol-marker meshcore" aria-hidden="true"></i>MeshCore
      </span><span>→ Transmitter to receiver</span>
    </div>
    <label class="all-links">
      <input type="checkbox" bind:checked={showAllLinks} />Show all links
    </label>
  </div>
  <p class="scope-note">
    {showAllLinks
      ? "Showing all 10,000 synthetic links. Dense overlap is expected."
      : "Showing links for the selected node. All 5,000 nodes remain in the dataset."}
    Solid: local reception. Dashed on map: reported neighbor. Topology uses arrows
    for both; the evidence table names the type.
  </p>
  <div class="workspace-grid">
    <NodeList {selectedId} onselect={selectNode} />
    {#key view}<RendererSurface
        {view}
        {selectedId}
        {showAllLinks}
        onselect={selectNode}
      />{/key}
    <Evidence {selectedId} />
  </div>
  <footer class="experiment-note">
    No radios, brokers, cloud models, tailnet changes, or external map requests.
    This sample establishes renderer compatibility; it does not claim production
    performance or a complete application.
  </footer>
</main>
