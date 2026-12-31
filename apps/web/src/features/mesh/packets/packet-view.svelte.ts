/* eslint-disable svelte/prefer-svelte-reactivity -- A new map replaces the old one, and no page reads the listeners. */

import type { Component } from "svelte";
import { readPackets, storePackets } from "../../../shared/packets";
import { withRetry } from "../../../shared/with-retry";
import type { Movement } from "./movements";
import type { Trace, TraceRouteProps, TraceStart } from "./trace.svelte";

/** A packet that is new, or that another radio reported in the meantime. */
export interface Arrival {
  movement: Movement;
  earlier: Movement | undefined;
}
/** The map can still load when the first packets arrive. Later ones would play too late. */
const EARLY_MS = 5_000;
type ArrivalListener = (arrivals: readonly Arrival[], more: boolean) => void;

export type PacketView = ReturnType<typeof createPacketView>;

/**
 * What the map, the page with the latest packets, and the page of a radio share.
 * It is small, because everything that draws or asks loads only when it is used.
 */
export function createPacketView() {
  let on = $state(readPackets());
  let movements = $state.raw<readonly Movement[] | null>(null);
  let names = $state.raw<ReadonlyMap<string, string>>(new Map());
  let time = $state("");
  let failure = $state("");
  let trace = $state.raw<Trace | null>(null);
  let TraceRoute = $state.raw<Component<TraceRouteProps> | null>(null);
  /** Grows when a permission or a session ends. */
  let sessions = 0;
  const listeners = new Set<ArrivalListener>();
  let early: {
    arrivals: readonly Arrival[];
    more: boolean;
    at: number;
  } | null = null;

  return {
    get on() {
      return on;
    },
    /** From newest to oldest. Unset until the first answer. */
    get movements() {
      return movements;
    },
    get names() {
      return names;
    },
    /** When the server answered, which is the time that ages count from. */
    get time() {
      return time;
    },
    get failure() {
      return failure;
    },
    set failure(text) {
      failure = text;
    },
    get trace() {
      return trace;
    },
    /** Shows the trace. It loads together with the first one. */
    get TraceRoute() {
      return TraceRoute;
    },
    toggle(): void {
      on = !on;
      early = null;
      storePackets(on);
    },
    show(
      next: readonly Movement[],
      nextNames: ReadonlyMap<string, string>,
      at: string,
    ): void {
      movements = next;
      names = nextNames;
      time = at;
      failure = "";
    },
    announce(arrivals: readonly Arrival[], more: boolean): void {
      early = !listeners.size
        ? { arrivals, more, at: performance.now() }
        : null;
      for (const listener of listeners) listener(arrivals, more);
    },
    onarrival(listener: ArrivalListener): () => void {
      listeners.add(listener);
      if (early && performance.now() - early.at < EARLY_MS)
        listener(early.arrivals, early.more);
      early = null;
      return () => listeners.delete(listener);
    },
    async startTrace(start: TraceStart): Promise<void> {
      const session = sessions;
      const [{ Trace }, panel] = await Promise.all([
        withRetry(() => import("./trace.svelte")),
        withRetry(() => import("./TraceRoute.svelte")),
      ]);
      // The person who pressed the button is gone, so nothing is sent for them.
      if (session !== sessions || !start.allowed()) return;
      TraceRoute = panel.default;
      trace?.dispose();
      trace = new Trace(start);
    },
    /** What was read with a permission must not outlive it. */
    forget(): void {
      sessions += 1;
      trace?.dispose();
      trace = null;
      movements = null;
      names = new Map();
      time = failure = "";
      early = null;
    },
  };
}
