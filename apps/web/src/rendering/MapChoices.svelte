<script lang="ts">
  import { onMount } from "svelte";
  import type { Placing, Point } from "./contracts";

  let {
    point,
    placing = null,
    onplace,
    oncenter,
    onall,
    onclose,
  }: {
    /** Where the person pressed. */
    point: Point;
    /** The radio that can stand here. */
    placing?: Placing | null;
    onplace: (point: Point) => void;
    oncenter: (point: Point) => void;
    onall: () => void;
    onclose: () => void;
  } = $props();
  let box: HTMLDivElement;

  function choose(action?: () => void): void {
    action?.();
    onclose();
    document
      .querySelector<HTMLElement>(".renderer-canvas canvas")
      ?.focus({ preventScroll: true });
  }

  onMount(() => {
    box.querySelector("button")?.focus({ preventScroll: true });
  });
</script>

<!-- svelte-ignore a11y_no_noninteractive_element_interactions (Escape and a press elsewhere close the two buttons inside) -->
<div
  class="renderer-choices"
  role="group"
  aria-label="This place on the map"
  tabindex="-1"
  bind:this={box}
  style:--x={`${point.x}px`}
  style:--y={`${point.y}px`}
  onfocusout={(event) => {
    if (!box.contains(event.relatedTarget as Node | null)) onclose();
  }}
  onkeydown={(event) => {
    if (event.key !== "Escape") return;
    event.preventDefault();
    choose();
  }}
>
  {#if placing}<button
      type="button"
      class="ui-button button-quiet"
      onclick={() => {
        // The page of the radio takes the focus.
        onplace(point);
        onclose();
      }}
    >
      Put <bdi>{placing.name}</bdi> here
    </button>{/if}
  <button
    type="button"
    class="ui-button button-quiet"
    onclick={() => choose(() => oncenter(point))}
  >
    Center here
  </button>
  <button
    type="button"
    class="ui-button button-quiet"
    onclick={() => choose(onall)}
  >
    Show all radios
  </button>
</div>
