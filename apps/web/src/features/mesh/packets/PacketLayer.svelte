<script lang="ts">
  import { onMount, untrack } from "svelte";
  import type { MapOverlay } from "../../../rendering/contracts";
  import type { Flight } from "../../../rendering/flight";
  import {
    createPacketPlayer,
    type PacketPlayer,
  } from "../../../rendering/packet-player";
  import {
    DEFAULT_TRAFFIC_VISIBILITY,
    type TrafficVisibility,
  } from "../../../rendering/traffic-visibility";
  import Icon from "../../../ui/Icon.svelte";
  import { isPlainClick } from "../../../shared/navigation";
  import type { MeshState } from "../mesh-state.svelte";
  import { ruleArrivals } from "./feed";
  import {
    flightOf,
    type Movement,
    movementDetail,
    movementTitle,
    routeLegs,
  } from "./movements";
  import type { PacketView } from "./packet-view.svelte";
  import { radiosOf } from "./radios";

  let {
    view,
    mesh,
    overlay,
    traffic = DEFAULT_TRAFFIC_VISIBILITY,
    onopen,
  }: {
    view: PacketView;
    mesh: MeshState;
    overlay: MapOverlay;
    traffic?: TrafficVisibility;
    /** Opens the list of the latest packets. */
    onopen: () => void;
  } = $props();

  let player = $state.raw<PacketPlayer | null>(null);
  let current = $state.raw<Movement | null>(null);
  let ruleCurrent = $state.raw<Movement | null>(null);
  /** Packets that found no free place since the last one started. */
  let skipped = $state.raw<{
    count: number;
    messages: boolean;
    more: boolean;
  } | null>(null);
  // eslint-disable-next-line svelte/prefer-svelte-reactivity -- Only the player and its callbacks use it.
  const started = new Map<string, Movement>();
  const ruleFlights = new WeakMap<Flight, Movement>();

  const radios = $derived(radiosOf(mesh, view));
  /** The route belongs to the page of its radio. */
  const trace = $derived(
    view.trace && mesh.node?.id === view.trace.target ? view.trace : null,
  );
  const more = $derived(
    skipped
      ? `${skipped.more ? "More than " : ""}${skipped.count.toLocaleString("en-US")} more ${skipped.messages ? "message" : "packet"}${skipped.count === 1 ? "" : "s"}`
      : "",
  );

  onMount(() => {
    const own = createPacketPlayer(
      overlay,
      (id) => radios.own(id),
      (id) => {
        const movement = started.get(id);
        started.delete(id);
        if (movement) current = movement;
      },
      (flight) => {
        if (!flight) skipped = null;
        if (!view.on) ruleCurrent = (flight && ruleFlights.get(flight)) ?? null;
      },
      (id) => trace?.names.get(id) ?? radios.name(id),
    );
    own.setVisibility(untrack(() => traffic));
    player = own;
    const stopArrivals = view.onarrival((arrivals, truncated) => {
      if (mesh.paused || document.visibilityState === "hidden") return;
      const playing = view.on
        ? arrivals
        : ruleArrivals(arrivals, view.movements ?? []);
      const left: Movement[] = [];
      for (const { movement, earlier } of playing) {
        // The page of the radio already shows its own trace.
        if (trace?.id && movement.command_id === trace.id) continue;
        // An earlier report of the same packet can still wait for its turn.
        const waits = started.get(movement.id);
        started.set(movement.id, movement);
        const flight = flightOf(movement, earlier);
        if (!view.on) ruleFlights.set(flight, movement);
        if (own.play(flight)) continue;
        if (waits) started.set(movement.id, waits);
        else started.delete(movement.id);
        if (!earlier) left.push(movement);
      }
      skipped =
        view.on && left.length
          ? {
              count: left.length,
              messages: left.every(({ kind }) => kind === "message"),
              more: truncated,
            }
          : null;
    });
    const hide = (): void => {
      if (document.visibilityState === "hidden") stop();
    };
    document.addEventListener("visibilitychange", hide);
    return () => {
      stopArrivals();
      document.removeEventListener("visibilitychange", hide);
      own.dispose();
      overlay.calm(false);
    };
  });

  function stop(): void {
    player?.stop();
    started.clear();
    skipped = null;
    ruleCurrent = null;
  }

  let wasOn = untrack(() => view.on);
  $effect(() => {
    if (mesh.paused || (wasOn && !view.on)) untrack(stop);
    wasOn = view.on;
    if (!view.on) current = null;
  });
  $effect(() => overlay.calm(view.on || trace !== null));
  $effect(() => {
    player?.setVisibility(traffic);
  });
  $effect(() => {
    const routes = trace?.routes ?? null;
    const plays = trace?.plays ?? 0;
    const phase = trace?.phase;
    const paused = mesh.paused;
    // While the status of a request is unknown, an answer can still come.
    const lost =
      phase === "silent" || (phase === "failed" && !trace?.retryStatus);
    const legs = routes?.flatMap(routeLegs) ?? [];
    player?.trace(
      // A request that never got an ID did not go out, so it has no line.
      !trace || (phase === "failed" && !trace.id)
        ? null
        : {
            from: trace.sender,
            to: trace.target,
            // A route that names no two radios leaves the way unknown.
            legs: legs.length ? legs : null,
            end: lost ? "lost" : phase === "answered" ? "answered" : undefined,
            breathing: (phase === "waiting" || phase === "asking") && !paused,
            // Rings start when the radio sends, and not while the request waits.
            sending:
              phase === "asking" &&
              untrack(() => trace.take("sending")) &&
              !paused,
            moving: untrack(() => plays > 0 && trace.take("moving") && !paused),
          },
    );
  });

  const named = $derived(view.on ? current : ruleCurrent);
</script>

{#if view.on || ruleCurrent}
  <a
    class="packet-note"
    title="Latest packets"
    href="/packets"
    onclick={(event) => {
      if (!isPlainClick(event)) return;
      event.preventDefault();
      onopen();
    }}
  >
    <Icon name="packets" />
    <span class="sr-only">Latest packets:</span>
    <strong>
      {mesh.paused
        ? "Paused"
        : view.on && view.failure
          ? "The packets could not load"
          : named
            ? movementTitle(named, radios)
            : "Waiting for the next packet"}
    </strong>
    {#if named && !mesh.paused && (!view.on || !view.failure)}<span
        class="metadata"
      >
        {movementDetail(named, radios)}
      </span>{/if}
    {#if more}<span class="metadata">{more}</span>{/if}
  </a>
{/if}
