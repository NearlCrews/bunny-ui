<script lang="ts">
  import { untrack } from "svelte";
  import type { Place, Scene } from "../../rendering/contracts";
  import RendererSurface from "../../rendering/RendererSurface.svelte";
  import { withRetry } from "../../shared/with-retry";
  import FeatureBoundary from "../../ui/FeatureBoundary.svelte";
  import LazyFeature from "../../ui/LazyFeature.svelte";
  import type { PacketView } from "./packets/packet-view.svelte";
  import type { MeshState } from "./mesh-state.svelte";

  const loadGraphEmpty = () => import("./GraphEmpty.svelte");
  const loadLayer = () =>
    withRetry(() => import("./packets/PacketLayer.svelte"));

  let {
    mesh,
    packets,
    ruleRequests,
    drawing,
    still,
    basemap,
    choosing,
    compactTools,
    onplace,
    onselect,
    onempty,
    onpackets,
  }: {
    mesh: MeshState;
    packets: PacketView;
    ruleRequests: boolean;
    drawing: "map" | "topology";
    /** Hundreds of radios can arrive at once. The drawing waits for the end of the steps. */
    still: boolean;
    basemap: string;
    /** A page of the mesh is open, so its radio shows its route, and a press can put it somewhere. */
    choosing: boolean;
    compactTools: boolean;
    onselect: (kind: "node" | "link", id: string) => void;
    onplace: (id: string, place: Place) => void;
    onempty?: () => void;
    /** Opens the list of the latest packets. */
    onpackets: () => void;
  } = $props();

  let shown: Scene | null = null;
  const scene = $derived.by(() => {
    if (!still || !shown)
      shown = still ? untrack(() => mesh.scene) : mesh.scene;
    return shown;
  });
  const moving = $derived(
    packets.on ||
      (choosing &&
        packets.trace !== null &&
        packets.trace.target === mesh.node?.id),
  );
</script>

{#key drawing}
  <FeatureBoundary
    id={`core.workspace.${drawing}`}
    title={drawing === "map" ? "Map" : "Topology"}
    onreload={mesh.reload}
  >
    {#if mesh.data}
      <RendererSurface
        {scene}
        {compactTools}
        mode={drawing}
        basemap={basemap || null}
        contextKey={mesh.query}
        paused={mesh.paused}
        onpause={mesh.pause}
        packets={packets.on}
        onpackets={packets.toggle}
        onshowall={mesh.showAll}
        placing={choosing ? mesh.placing : null}
        placeOnClick={mesh.selection?.tool === "place"}
        {onplace}
        {onempty}
        onselect={(id: string) => onselect("node", id)}
        onlinkselect={(id: string) => onselect("link", id)}
      >
        {#snippet overlay(map, traffic)}
          {#if moving || ruleRequests}
            {#await loadLayer() then { default: PacketLayer }}
              <PacketLayer
                view={packets}
                {mesh}
                overlay={map}
                {traffic}
                onopen={onpackets}
              />
            {:catch}
              {#if moving}
                <p class="packet-note">
                  The packets could not load. Reload the page.
                </p>
              {/if}
            {/await}
          {/if}
        {/snippet}
        {#snippet empty()}
          <LazyFeature load={loadGraphEmpty} title="Topology">
            {#snippet children({ default: GraphEmpty })}<GraphEmpty
                {mesh}
              />{/snippet}
          </LazyFeature>
        {/snippet}
      </RendererSurface>
    {/if}
  </FeatureBoundary>
{/key}
