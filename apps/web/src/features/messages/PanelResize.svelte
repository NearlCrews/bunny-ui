<script lang="ts">
  const KEY = "bunnyui.messages-width";
  const STEP = 32;
  /** More than any window has, so the panel keeps the largest width in every window. */
  const LARGEST = 1e5;
  /** A shorter movement is a press, not a drag. */
  const DRAG = 4;
  const root = document.documentElement;
  const style = getComputedStyle(root);
  const rem = Number.parseFloat(style.fontSize);
  const min =
    Number.parseFloat(style.getPropertyValue("--layout-panelWide")) * rem;

  let windowWidth = $state(0);
  let handle: HTMLElement;
  /** What a person chose, in pixels. The limits apply only to what is shown. */
  let chosen = $state(0);
  /** Where a drag started, without the width at that time. */
  let drag = $state<number | null>(null);
  let dragged = false;
  try {
    chosen = Number(localStorage.getItem(KEY)) || 0;
  } catch {
    // Without storage the choice lasts as long as this page.
  }

  /** The map keeps 20rem beside the panel and the space before it. */
  const max = $derived(Math.max(min, windowWidth - 21.125 * rem));
  const width = $derived(Math.round(Math.min(max, Math.max(min, chosen))));

  $effect(() => {
    const own = handle.closest<HTMLElement>(".app-panel")?.style;
    if (drag !== null) own?.setProperty("--panel-wide", `${width}px`);
    else {
      // The map follows the shared width, so it moves once and not with every step of a drag.
      own?.removeProperty("--panel-wide");
      root.style.setProperty("--panel-chosen", `${chosen}px`);
      try {
        localStorage.setItem(KEY, String(chosen));
      } catch {
        // Keep the choice in this page.
      }
    }
  });
  const toggle = (): void => {
    if (!dragged) chosen = width < max ? LARGEST : 0;
    dragged = false;
  };
</script>

<svelte:window bind:innerWidth={windowWidth} />

<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions (a separator with a position is a control) -->
<div
  class="app-panel-resize"
  role="separator"
  aria-label="Width of the message panel"
  aria-orientation="vertical"
  aria-valuemin={min}
  aria-valuemax={max}
  aria-valuenow={width}
  tabindex="0"
  bind:this={handle}
  onpointerdown={(event) => {
    if (event.button) return;
    handle.setPointerCapture(event.pointerId);
    dragged = false;
    drag = event.clientX - width;
  }}
  onpointermove={(event) => {
    if (drag === null) return;
    const next = event.clientX - drag;
    dragged ||= Math.abs(next - width) >= DRAG;
    if (dragged) chosen = next;
  }}
  onlostpointercapture={() => (drag = null)}
  onclick={toggle}
  ondblclick={() => (chosen = 0)}
  onkeydown={(event) => {
    const { key } = event;
    if (key === "Enter") toggle();
    else if (key === "Home") chosen = 0;
    else if (key === "End") chosen = LARGEST;
    else if (key === "ArrowLeft") chosen = width - STEP;
    else if (key === "ArrowRight") chosen = width + STEP;
    else return;
    event.preventDefault();
  }}
></div>
