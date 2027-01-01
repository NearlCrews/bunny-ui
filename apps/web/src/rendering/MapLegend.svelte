<script lang="ts">
  import Button from "../ui/Button.svelte";
  import type { LineOwner, RenderMode, RenderState, Scene } from "./contracts";
  import LineSample from "./LineSample.svelte";
  import { GRAPH_WIDTHS } from "./line-look";
  import { automaticLineLimit, graphLineLimit } from "./scene";
  import {
    DEFAULT_TRAFFIC_VISIBILITY,
    type TrafficVisibility,
  } from "./traffic-visibility";

  let {
    mode,
    scene,
    drawing,
    traffic,
    ontraffic,
    onown,
    onshowall,
    onannounce,
    onclose,
  }: {
    mode: RenderMode;
    scene: Scene;
    /** What the picture shows now. */
    drawing: RenderState;
    traffic: TrafficVisibility;
    ontraffic: (next: TrafficVisibility) => void;
    /** Moves the map to the own radios, when one has a position. */
    onown?: (() => void) | undefined;
    /** Null lets the size of the mesh decide again. */
    onshowall?: (value: boolean | null) => void;
    onannounce: (text: string) => void;
    onclose: () => void;
  } = $props();
  const id = $props.id();
  const NAMES: Record<LineOwner, string> = {
    own: "Your radios",
    opened: "A radio you open",
    other: "Other radios",
  };
  const map = $derived(mode === "map");
  const owners = $derived<LineOwner[]>(
    drawing.hasOwn ? ["own", "opened", "other"] : ["opened", "other"],
  );
  /** This page is about the connections of one report, so no choice applies. */
  const fixed = $derived(Boolean(scene.focusedReporter));
  const switches = $derived([
    ...(onshowall
      ? [
          {
            label: "All known connections",
            on: scene.showAllLinks ?? drawing.showsAll,
            set: (on: boolean) => onshowall(on),
          },
        ]
      : []),
    ...(map
      ? [
          {
            label: "Radio lines",
            on: traffic.radio,
            set: (radio: boolean) => ontraffic({ ...traffic, radio }),
          },
          {
            label: "MQTT lines",
            on: traffic.mqtt,
            set: (mqtt: boolean) => ontraffic({ ...traffic, mqtt }),
          },
        ]
      : []),
  ]);
  const hint = $derived(
    [
      drawing.hasOwn
        ? "Off shows your radios, the one you open, and reports you asked for."
        : "Off shows the radio you open and reports you asked for.",
      map
        ? `Until you choose, a map of up to ${automaticLineLimit} lines shows all.`
        : `Until you choose, a graph of up to ${graphLineLimit} lines shows all.`,
    ].join(" "),
  );
  const status = $derived.by(() => {
    const { visibleLinkCount: drawn, drawableLinkCount: drawable } = drawing;
    const sentences: string[] = [];
    if (drawn)
      sentences.push(
        `Drawing ${drawn.toLocaleString()} of ${drawable.toLocaleString()} ${drawable === 1 ? "line" : "lines"}.`,
      );
    else if (map && !fixed && !(traffic.radio && traffic.mqtt))
      sentences.push("No lines are showing. Radios stay on the map.");
    else if (onshowall && !drawing.showsAll && scene.links.length)
      sentences.push(
        "No lines yet. Open a radio, or turn on All known connections.",
      );
    else sentences.push("There are no connections to draw.");
    if (scene.reports)
      sentences.push(
        `Showing connections from ${scene.reports.loaded.toLocaleString()} of ${scene.reports.total.toLocaleString()} reports.`,
      );
    return sentences.join(" ");
  });

  /** The picture before the choice. The next one has the result to announce. */
  let before: number | null = null;
  function choose(change: () => void): void {
    before = drawing.renderedRevision;
    change();
  }
  $effect(() => {
    // Read first, so that the next picture runs this again.
    const { phase, renderedRevision } = drawing;
    if (before === null || phase !== "ready" || renderedRevision === before)
      return;
    before = null;
    onannounce(status);
  });

  function reset(): void {
    const chosen = map && !(traffic.radio && traffic.mqtt);
    // Without a change, no new picture comes that could announce the result.
    if (!chosen && (!onshowall || scene.showAllLinks === null)) return;
    choose(() => {
      if (chosen) ontraffic({ ...DEFAULT_TRAFFIC_VISIBILITY });
      onshowall?.(null);
    });
  }
</script>

<h2>What the lines mean</h2>
<ul class="legend-key">
  {#each owners as owner (owner)}<li>
      {#if map}<LineSample lines={[owner]} />{:else}<LineSample
          lines={[owner]}
          solid
          width={GRAPH_WIDTHS[owner]}
        />{/if}{NAMES[owner]}
    </li>{/each}
  {#if map}<li><LineSample lines={owners} mqtt />Over MQTT</li>
    <li><LineSample lines={["trace"]} />Traceroute in progress</li>{/if}
</ul>
<p class="metadata">
  {map
    ? "Thicker means a stronger signal. Dots have the color of the radio they belong to. A question mark means the way is not known yet, and a cross means no answer came. Select a line for details."
    : "Broken lines are neighbor reports, route hops, or guesses. Select a line for details."}
</p>
{#if switches.length}<fieldset class="legend-switches" disabled={fixed}>
    <legend>Lines to show</legend>
    {#each switches as { label, on, set }, index (label)}
      {const hinted = $derived(index === 0 && (fixed || Boolean(onshowall)))}
      <label class="ui-switch">
        <span>{label}</span>
        <input
          type="checkbox"
          role="switch"
          checked={on || (fixed && label !== "All known connections")}
          aria-describedby={hinted ? `${id}-hint` : undefined}
          onchange={(event) => {
            const { checked } = event.currentTarget;
            choose(() => set(checked));
          }}
        />
      </label>
      {#if hinted}<p class="metadata" id={`${id}-hint`}>
          {fixed ? "Showing only the connections this radio reported." : hint}
        </p>{/if}
    {/each}
  </fieldset>{/if}
{#if status}<p class="metadata">{status}</p>{/if}
<div class="renderer-group-actions">
  {#if onown}<Button
      variant="quiet"
      onclick={() => {
        onown();
        onclose();
      }}
    >
      Center on my radios
    </Button>{/if}
  {#if switches.length}<Button variant="quiet" disabled={fixed} onclick={reset}>
      Reset
    </Button>{/if}
  <Button variant="quiet" onclick={onclose}>Done</Button>
</div>
