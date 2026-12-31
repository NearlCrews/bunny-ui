<script lang="ts">
  import type { LineOwner } from "./contracts";
  import { mqttDash, radioDash } from "./line-look";

  type Line = LineOwner | "trace";
  let {
    lines,
    mqtt = false,
    traced = false,
    unnamed = false,
    solid = false,
    width = mqtt && !unnamed ? 3.8 : 4,
    length = 48,
  }: {
    /** One kind of line, or for dots over MQTT, each owner with equal dots. */
    lines: readonly Line[];
    mqtt?: boolean;
    /** A hop of a route that arrived: whole, with an arrow, in the color of its owner. */
    traced?: boolean;
    /** A traced hop past a radio without a name: broken, with a question mark. */
    unnamed?: boolean;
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
  const arrow = (line: Line): boolean => traced || line === "trace";
  const dots = $derived(mqttDash(width));
  const step = $derived(dots[1] ?? 0);
  /** The dots of each owner. Together they fill the sample. */
  const each = $derived(Math.floor(length / step / lines.length));
  const middle = $derived(length / 2);
  const end = $derived(length - width / 2);
  const dashOf = (line: Line): string =>
    (mqtt && !unnamed
      ? dots
      : solid || traced || line === "trace"
        ? []
        : radioDash(line, width)
    ).join(" ");
  function pathOf(line: Line, index: number): string {
    const start = width / 2 + index * each * step;
    if (lines.length > 1) return `M${start} 8H${start + (each - 0.75) * step}`;
    // The question mark and the arrow each keep their place clear.
    if (unnamed) return `M${start} 8h3M${end} 8h-3`;
    if (mqtt && arrow(line)) return `M${start} 8H${middle - 4}M${end} 8h0.01`;
    return `M${start} 8H${end}`;
  }
</script>

<!-- The words beside it say the same. -->
<svg
  class="line-sample"
  viewBox={`0 0 ${length} 16`}
  style:inline-size={`${length / 16}rem`}
  aria-hidden="true"
>
  {#each lines as line, index (line)}
    <g style:--line={COLORS[line]}>
      <path
        d={pathOf(line, index)}
        stroke-width={width}
        stroke-dasharray={dashOf(line) || undefined}
      />
      {#if unnamed}<path
          d={`M${middle - 3} 5.5a3 3 0 1 1 4.6 2.5q-1.6 1-1.6 2.2M${middle} 13.6v0.01`}
          stroke-width="2.2"
        />{:else if arrow(line)}<path
          d={`M${middle - 4} 2.5l8 5.5-8 5.5`}
          stroke-width="3"
        />{/if}
    </g>
  {/each}
</svg>
