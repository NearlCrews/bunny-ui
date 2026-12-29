<script lang="ts" module>
  /** Strokes on a grid of 16. The control around an icon has the name. */
  const PATHS = {
    plus: "M8 3v10M3 8h10",
    minus: "M3 8h10",
    pause: "M5.5 3.5v9M10.5 3.5v9",
    play: "M5 3.5v9l7.5-4.5z",
    left: "M9.5 3.5 5 8l4.5 4.5",
    right: "M6.5 3.5 11 8l-4.5 4.5",
    up: "M3.5 9.5 8 5l4.5 4.5",
    down: "M3.5 6.5 8 11l4.5-4.5",
    packets:
      "M8.4 7.6 2.7 13.3M7.4 4.9 4 8.3M11.1 8.6 7.7 12M11.3 2.7a2 2 0 1 0 0 4 2 2 0 1 0 0-4",
    group:
      "M6.4 1.9a6.3 6.3 0 0 1 3.2 0M12.5 3.6a6.3 6.3 0 0 1 1.6 2.8M14.1 9.6a6.3 6.3 0 0 1-1.6 2.8M9.6 14.1a6.3 6.3 0 0 1-3.2 0M3.5 12.4a6.3 6.3 0 0 1-1.6-2.8M1.9 6.4a6.3 6.3 0 0 1 1.6-2.8M6.2 6.2h.01M10 7h.01M7.4 10h.01",
    lines: "M2.5 5.5h11M2.5 10.5h.01M6.2 10.5h.01M9.8 10.5h.01M13.5 10.5h.01",
    move: "M8 2v12M2 8h12M6 4l2-2 2 2M6 12l2 2 2-2M4 6 2 8l2 2M12 6l2 2-2 2",
    menu: "M3 4.5h10M3 8h10M3 11.5h10",
  };
  export type IconName = keyof typeof PATHS;
</script>

<script lang="ts">
  let { name }: { name: IconName } = $props();
</script>

<svg
  class="icon"
  viewBox="0 0 16 16"
  fill="none"
  stroke="currentColor"
  stroke-width="1.75"
  stroke-linecap="round"
  stroke-linejoin="round"
  aria-hidden="true"
>
  <path d={PATHS[name]} />
</svg>
