<script lang="ts">
  import type { ComponentProps } from "svelte";
  import Icon from "../ui/Icon.svelte";
  import LazyFeature from "../ui/LazyFeature.svelte";
  import type MapLegend from "./MapLegend.svelte";

  let {
    open = $bindable(false),
    ...legend
  }: { open?: boolean } & Omit<ComponentProps<typeof MapLegend>, "onclose"> =
    $props();
  const loadLegend = () => import("./MapLegend.svelte");
  const name = $derived(legend.mode === "map" ? "Map legend" : "Graph legend");
  let summary: HTMLElement;
</script>

<details data-floating-layer bind:open>
  <summary
    bind:this={summary}
    aria-label={name}
    data-tip="What the lines mean, and which to show"
  >
    <Icon name="lines" />
  </summary>
  {#if open}<div class="renderer-popover">
      <LazyFeature load={loadLegend} title={name}>
        {#snippet children({ default: MapLegend })}<MapLegend
            {...legend}
            onclose={() => {
              open = false;
              summary.focus();
            }}
          />{/snippet}
      </LazyFeature>
    </div>{/if}
</details>
