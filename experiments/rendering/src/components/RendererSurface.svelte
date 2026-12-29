<script lang="ts">
  import { onMount } from "svelte";
  import { links, nodes } from "../fixtures";
  import type { Renderer, RendererState, View } from "../renderers/contracts";
  import { createMap } from "../renderers/map";
  import { createTopology } from "../renderers/topology";
  import "../styles/renderer.css";

  let {
    view,
    selectedId,
    showAllLinks,
    onselect,
  }: {
    view: View;
    selectedId: string;
    showAllLinks: boolean;
    onselect: (id: string) => void;
  } = $props();

  let container: HTMLDivElement;
  let renderer = $state.raw<Renderer>();
  let renderState = $state<RendererState>({
    phase: "loading",
    webgl2: false,
    message: "Preparing renderer.",
    renderedRevision: 0,
    visibleLinkCount: 0,
  });

  onMount(() => {
    try {
      const create = view === "Map" ? createMap : createTopology;
      renderer = create(
        container,
        (next) => {
          renderState = next;
        },
        onselect,
      );
      renderer.select(selectedId, showAllLinks);
    } catch {
      renderState = {
        phase: "failed",
        webgl2: false,
        message: `${view} rendering is unavailable. All fixture data remains available in the node list.`,
        renderedRevision: 0,
        visibleLinkCount: 0,
      };
    }
    return () => renderer?.dispose();
  });

  $effect(() => {
    renderer?.select(selectedId, showAllLinks);
  });
</script>

<section
  class="renderer-surface"
  aria-label={`${view} visualization`}
  data-testid="renderer-surface"
  data-renderer={view.toLowerCase()}
  data-ready={renderState.phase === "ready"}
  data-phase={renderState.phase}
  data-webgl2={renderState.webgl2}
  data-node-count={nodes.length}
  data-link-count={links.length}
  data-rendered-revision={renderState.renderedRevision}
  data-visible-link-count={renderState.visibleLinkCount}
>
  <div class="renderer-canvas" bind:this={container}></div>
  <div class="renderer-caption">
    <strong>
      {view === "Map"
        ? "Synthetic geography"
        : "Independent protocol components"}
    </strong>
    <span>
      {view === "Map"
        ? "No basemap · No tile requests"
        : "Fixed layout · No inferred RF bridges"}
    </span>
  </div>
  <div class="renderer-controls" aria-label={`${view} view controls`}>
    <button
      type="button"
      onclick={() => renderer?.zoom(1)}
      disabled={renderState.phase !== "ready"}
      aria-label={`Zoom in ${view.toLowerCase()}`}
    >
      +
    </button>
    <button
      type="button"
      onclick={() => renderer?.zoom(-1)}
      disabled={renderState.phase !== "ready"}
      aria-label={`Zoom out ${view.toLowerCase()}`}
    >
      −
    </button>
    <button
      type="button"
      onclick={() => renderer?.reset()}
      disabled={renderState.phase !== "ready"}
    >
      Reset view
    </button>
  </div>
  {#if renderState.phase === "failed"}
    <div class="renderer-failure">
      <h2>Structured view available</h2>
      <p>{renderState.message}</p>
      <a href="#node-list">Go to node list</a>
    </div>
  {/if}
  <p class="renderer-status" role="status" data-testid="renderer-status">
    {renderState.message}
  </p>
</section>
