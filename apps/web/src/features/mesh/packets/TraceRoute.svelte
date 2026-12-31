<script lang="ts">
  import { onMount, tick } from "svelte";
  import LineSample from "../../../rendering/LineSample.svelte";
  import { dateTime } from "../../../shared/format";
  import { turnOnSending } from "../../../shared/sending";
  import Advanced from "../../../ui/Advanced.svelte";
  import Button from "../../../ui/Button.svelte";
  import SendingPaused from "../../../ui/SendingPaused.svelte";
  import { signalWords } from "../radio-words";
  import {
    hopOwners,
    type RoutePath,
    routeSignals,
    routeWords,
  } from "./movements";
  import type { TraceRouteProps } from "./trace.svelte";

  let {
    mesh,
    trace,
    name,
    canTurnOn,
    pending,
    onexpired,
    onagain,
  }: TraceRouteProps = $props();

  let heading: HTMLHeadingElement;
  const nameOf = (id: string): string =>
    mesh.data?.nodes.find((node) => node.id === id)?.name ??
    trace.names.get(id) ??
    "a radio without a name";
  const done = $derived(trace.phase !== "waiting" && trace.phase !== "asking");
  const isOwn = (id: string): boolean =>
    Boolean(mesh.data?.nodes.find((node) => node.id === id)?.own_source_id);
  const line = (route: RoutePath): string =>
    `${route.direction === "forward" ? "There" : "Back"}: ${routeWords(route, nameOf)}`;
  const radioName = (id: string | null | undefined): string =>
    id ? nameOf(id) : "Unknown radio";
  const sourceName = (id: string | null | undefined): string | undefined =>
    mesh.data?.sources.find((source) => source.id === id)?.name;
  const signalEvidence = (route: RoutePath, index: number): string => {
    if (route.mqtt?.[index])
      return "Over MQTT. There is no radio signal to measure.";
    if (!route.nodes[index] || !route.nodes[index + 1])
      return "The trace did not identify one of the radios.";
    const snr = route.snr_db?.[index];
    return snr == null
      ? "Signal unknown. This trace has no usable reading for this hop."
      : `${radioName(route.nodes[index + 1])} reported ${signalWords(snr)}.`;
  };
  /** Why a part of the route, or all of it, is not on the map. */
  const missing = $derived.by(() => {
    const placed = new Set(
      mesh.data?.nodes.flatMap(({ id, position }) => (position ? id : [])),
    );
    // A radio that a filter hides is not drawn either. A gap in the route is.
    const [first, ...others] = new Set(
      trace.routes?.flatMap(({ nodes }) =>
        nodes.filter((id) => id !== null && !placed.has(id)),
      ),
    );
    if (!first) return "";
    const who = others.length
      ? `${others.length + 1} of these radios are`
      : `${nameOf(first)} is`;
    // A route that starts or ends without a place has nothing to join there.
    return trace.routes?.some(
      ({ nodes }) =>
        !placed.has(nodes[0] ?? "") || !placed.has(nodes.at(-1) ?? ""),
    )
      ? `${who} not on the map, so not all of the route is drawn.`
      : `${who} not on the map. A dashed line with a label passes over the gap.`;
  });
  const text = $derived.by(() => {
    if (trace.phase === "waiting")
      return `Waiting to ask ${name}. BunnyUI leaves time between requests.`;
    if (trace.phase === "asking")
      return `Asking ${name} for the route${trace.overMqtt ? " over MQTT" : ""}. This can take a minute.`;
    if (trace.phase === "silent")
      return `${name} did not answer. BunnyUI cannot tell how far the request got.`;
    if (trace.phase === "failed") return trace.error;
    if (trace.unread === "again")
      return `${name} answered, but BunnyUI could not read the route.`;
    if (trace.unread === "gone")
      return `${name} answered, but BunnyUI no longer has the route.`;
    if (!trace.routes)
      return `${name} answered, but the reply did not include the route.`;
    return "";
  });

  // The button that a person pressed is gone, so the focus moves to its result.
  const keepFocus = (): void => {
    if (document.activeElement === document.body)
      heading.focus({ preventScroll: true });
  };
  onMount(keepFocus);

  async function read(): Promise<void> {
    await trace.read();
    await tick();
    keepFocus();
  }
</script>

<h2 tabindex="-1" bind:this={heading}>Route</h2>
<div role="status">
  {#if text && !trace.sendingPaused}<p class="metadata">{text}</p>{/if}
  {#if trace.routes}
    <ul class="trace-route">
      {#each trace.routes as route (route.direction)}
        {const signals = $derived(routeSignals(route, nameOf))}
        {const owners = $derived(hopOwners(route, isOwn, trace.target))}
        <li>
          {#if !signals.length}<LineSample
              lines={owners}
              traced
              mqtt
              length={28}
            />{/if}{line(route)}
          {#each signals as { text, ...way }, index (index)}<p class="metadata">
              <!-- One sentence for all hops shows each kind of line that they have. -->
              {#each signals.length > 1 ? owners.slice(index, index + 1) : new Set(owners) as owner (owner)}<LineSample
                  lines={[owner]}
                  traced
                  {...way}
                  length={28}
                />{/each}{text}
            </p>{/each}
        </li>
      {/each}
    </ul>
    {#if missing}<p class="metadata">{missing}</p>{/if}
    {#if !trace.routes.some((route) => route.direction === "reverse")}<p
        class="metadata"
      >
        The way back is unknown.
      </p>{/if}
  {/if}
</div>
{#if trace.routes}
  <Advanced label="Hop evidence">
    {#each trace.routes as route (route.direction)}
      {const source = $derived(sourceName(route.source_id))}
      <section
        aria-label={route.direction === "forward"
          ? "Outbound hops"
          : "Return hops"}
      >
        <h3>{route.direction === "forward" ? "There" : "Back"}</h3>
        {#if route.observed_at}<p class="metadata">
            Observed {dateTime(route.observed_at)}{source
              ? ` through ${source}`
              : ""}.
          </p>{/if}
        <ul>
          {#each route.nodes.slice(1) as receiver, index (index)}
            <li>
              <bdi>{radioName(route.nodes[index])}</bdi> to
              <bdi>{radioName(receiver)}</bdi>.
              {signalEvidence(route, index)}
            </li>
          {/each}
        </ul>
        {#if !route.complete}<p class="metadata">
            The rest of this direction is unknown.
          </p>{/if}
      </section>
    {/each}
  </Advanced>
{/if}
{#if trace.sendingPaused}<SendingPaused
    {canTurnOn}
    focusAfter={() => heading}
    onchanged={() => trace.turnedOn()}
    onturnon={() => turnOnSending(onexpired)}
  />
{:else if done}
  <div class="radio-actions">
    {#if trace.routes}<Button
        onclick={() => trace.replay()}
        disabled={mesh.paused}
      >
        Show it again
      </Button>{/if}
    {#if trace.retryStatus || trace.unread === "again"}<Button
        pending={trace.reading}
        onclick={() => void read()}
      >
        {trace.retryStatus ? "Check request again" : "Load it again"}
      </Button>{/if}
    <Button
      {pending}
      onclick={onagain}
      disabled={mesh.paused}
      data-trace-opener
    >
      {trace.id ? "Send it again" : "Try again"}
    </Button>
  </div>
  {#if canTurnOn && !trace.id && trace.phase === "failed"}
    <a class="text-link" href={`/sources/settings/${trace.source}`}>
      Open the settings of your radio
    </a>
  {/if}
{/if}
