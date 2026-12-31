<script lang="ts">
  import type { LineOwner } from "./contracts";
  import { mqttDash, radioDash } from "./line-look";

  type Line = LineOwner | "trace";
  let {
    lines,
    mqtt = false,
    solid = false,
    width = mqtt ? 3.8 : 4,
    length = 48,
  }: {
    /** One kind of line, or for dots over MQTT, each owner with two dots. */
    lines: readonly Line[];
    mqtt?: boolean;
    /** In the graph a dash says how a line is known, and not whose it is. */
    solid?: boolean;
    width?: number;
    length?: number;
  } = $props();
  const COLORS: Record<Line, string> = {
    own: "var(--color-map-line)",
    opened: "var(--color-map-lineOpened)",
    other: "var(--color-map-lineOther)",
    trace: "var(--color-map-lineTrace)",
  };
  const dots = $derived(mqttDash(width));
  const pair = $derived(2 * (dots[1] ?? 0));
  const dashOf = (line: Line): string =>
    (mqtt
      ? dots
      : solid || line === "trace"
        ? []
        : radioDash(line, width)
    ).join(" ");
</script>

<!-- The words beside it say the same. -->
<svg
  class="line-sample"
  viewBox={`0 0 ${length} 16`}
  style:inline-size={`${length / 16}rem`}
  aria-hidden="true"
>
  {#each lines as line, index (line)}
    {const start = $derived(width / 2 + index * pair)}
    <g style:--line={COLORS[line]}>
      <path
        d={`M${start} 8H${lines.length > 1 ? start + 0.75 * pair : length - width / 2}`}
        stroke-width={width}
        stroke-dasharray={dashOf(line) || undefined}
      />
      {#if line === "trace"}<path
          d={`M${length / 2 - 4} 2.5l8 5.5-8 5.5`}
          stroke-width="3"
        />{/if}
    </g>
  {/each}
</svg>
