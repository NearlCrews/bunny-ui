/* eslint-disable svelte/prefer-svelte-reactivity -- A new map replaces the old one, and no page reads the unseen phases. */

import type {
  Command,
  CommandState,
  CommandSubmitInput,
  MovementPage,
} from "../../../../../../contracts/foundation-client/types.gen";
import {
  errorMessage,
  isUnauthorized,
  MutationKey,
  request,
} from "../../../shared/api";
import { commandApi } from "../../../shared/command-api";
import type { MeshState } from "../mesh-state.svelte";
import { reasonWords } from "../radio/request-words";
import {
  rememberRequestChannel,
  requestChannel,
  type RequestChannel,
} from "../request-channel";
import type { RoutePath } from "./movements";

export interface TraceStart {
  /** The radio that the person asks for the route. */
  target: string;
  /** The person's own radio, and the connection that sends for it. */
  sender: string | null;
  source: string;
  channel: RequestChannel;
  epoch: string;
  allowed: () => boolean;
  onexpired: () => void;
}

export interface TraceRouteProps {
  mesh: MeshState;
  trace: Trace;
  /** The radio that was asked. */
  name: string;
  /** This person can end the pause of all sending. */
  canTurnOn: boolean;
  onexpired: () => void;
  /** A new request is about to start. */
  pending: boolean;
  onagain: () => void;
}

/**
 * - `waiting`: BunnyUI has the request, and it is not in the air yet.
 * - `asking`: the radio sent it, or is about to.
 * - `answered`: the answer is here. `routes` stays unset if it named no way.
 * - `silent`: nobody answered in time.
 * - `failed`: the request did not go out, or nobody knows if it did.
 */
type Phase = "waiting" | "asking" | "answered" | "silent" | "failed";

const POLL_MS = 2_000;
const POLL_FAILURES = 5;
/** The answer is stored just before the packet view can read it. */
const ROUTE_READS = 5;
const PHASES: Partial<Record<CommandState, Phase>> = {
  accepted: "waiting",
  queued: "waiting",
  completed: "answered",
  no_response: "silent",
  rejected: "failed",
  outcome_unknown: "failed",
  expired: "failed",
  canceled: "failed",
};
const FAILURES: Partial<Record<CommandState, string>> = {
  rejected: "Your radio did not accept the request.",
  outcome_unknown:
    "BunnyUI lost the connection to your radio. The request may or may not have been sent.",
  expired: "The request was not sent in time.",
  canceled: "The request was canceled before it was sent.",
};
/** The server lists this many minutes. */
const LISTED_MS = 15 * 60_000;
/** How far back a page goes. A full one stops at its oldest packet. */
const reach = (page: MovementPage): number => {
  const oldest = page.truncated ? page.movements.at(-1) : undefined;
  return oldest ? Date.parse(oldest.at) : Date.parse(page.cursor) - LISTED_MS;
};
/** The other radio reported an error, so the request did reach it. */
const refusedBy = (command: Command, target: string): boolean =>
  Boolean(
    command.evidence?.some(
      ({ kind, origin_id }) => kind === "routing_error" && origin_id === target,
    ),
  );
/** A lost answer to the same request must not send it twice. */
const key = new MutationKey();

/** One request for a route. It goes on while the person looks at other pages. */
export class Trace {
  readonly target: string;
  readonly sender: string | null;
  /** The connection that sends for the person's radio. */
  readonly source: string;
  phase = $state<Phase>("waiting");
  /** The other radio is reached only over MQTT, so the request takes that way. */
  overMqtt = $state(false);
  error = $state("");
  /** Nothing went out, because all sending is paused. */
  sendingPaused = $state(false);
  routes = $state.raw<readonly RoutePath[] | null>(null);
  /** Radios of the route that the map may not have. */
  names: ReadonlyMap<string, string> = new Map();
  /** Grows when the map has to play the route. */
  plays = $state(0);
  /**
   * The answer is there, but BunnyUI could not read what it says. `gone` means that
   * the server no longer lists it, so another read cannot help.
   */
  unread = $state<"" | "again" | "gone">("");
  reading = $state(false);
  retryStatus = $state(false);
  /** The ID of the request. It stays empty when BunnyUI sent nothing. */
  id = "";
  private answeredAt = Number.POSITIVE_INFINITY;
  private readonly start: TraceStart;
  private readonly controller = new AbortController();
  private readonly unseen = new Set(["sending"]);

  constructor(start: TraceStart) {
    this.start = start;
    this.target = start.target;
    this.sender = start.sender;
    this.source = start.source;
    void this.run().catch((failure: unknown) => {
      if (this.controller.signal.aborted) return;
      if (isUnauthorized(failure)) start.onexpired();
      this.fail(errorMessage(failure));
    });
  }

  /** True once, so that a page which opens again does not play it again. */
  take(what: "sending" | "moving"): boolean {
    return this.unseen.delete(what);
  }

  replay(): void {
    this.unseen.add("moving");
    this.plays += 1;
  }

  dispose(): void {
    this.controller.abort();
  }

  private fail(text: string): void {
    this.phase = "failed";
    this.error = text;
  }

  private async run(): Promise<void> {
    const { signal } = this.controller;
    const body = await this.prepare(signal);
    if (!body) return;
    const command = await commandApi.submit(body, key.forBody(body), signal);
    key.reset();
    if (command.state !== "rejected")
      rememberRequestChannel(this.start.channel);
    this.id = command.request.id;
    await this.checkStatus(command, signal);
  }

  private async checkStatus(
    initial: Command | null,
    signal: AbortSignal,
  ): Promise<void> {
    let command = initial;
    let failures = 0;
    for (;;) {
      if (signal.aborted) return;
      if (command) {
        const phase = PHASES[command.state] ?? "asking";
        if (phase === "answered") {
          this.answeredAt = Date.parse(command.changed_at);
          await this.readRoutes(signal);
          return;
        }
        if (phase === "failed") {
          this.fail(
            refusedBy(command, command.request.target.native_id)
              ? "The other radio refused the request."
              : (FAILURES[command.state] ?? "The request failed."),
          );
          return;
        }
        this.phase = phase;
        if (phase === "silent") return;
      }
      await this.pause(signal);
      if (signal.aborted) return;
      if (document.visibilityState === "hidden") continue;
      try {
        command = await commandApi.get(this.id, signal);
        failures = 0;
      } catch (failure) {
        // The request is already with the radio, so its result still counts.
        if (signal.aborted) return;
        if (isUnauthorized(failure)) {
          this.start.onexpired();
          return;
        }
        if (++failures === POLL_FAILURES) {
          this.retryStatus = true;
          this.fail(
            "BunnyUI could not check the request. The radio may still answer.",
          );
          return;
        }
      }
    }
  }

  private async prepare(
    signal: AbortSignal,
  ): Promise<CommandSubmitInput | null> {
    const [options, control] = await Promise.all([
      commandApi.capabilities(this.target, signal),
      commandApi.control(signal),
    ]);
    const source = options.sources.find((item) => item.id === this.source);
    const channel = this.start.channel;
    const current = source ? requestChannel(source, channel.index) : null;
    this.sendingPaused = control.paused;
    this.overMqtt = options.mqtt_only;
    if (signal.aborted) return null;
    if (!this.start.allowed()) this.fail("This view cannot send right now.");
    else if (control.paused) this.fail("Sending is paused.");
    else if (options.reason)
      this.fail(`BunnyUI sent nothing. ${reasonWords(options.reason)}`);
    else if (!source?.ready)
      this.fail(
        `Your radio cannot send right now. ${reasonWords(source?.reason)}`.trim(),
      );
    else if (options.epoch !== this.start.epoch)
      this.fail(
        "The radio setup changed. Review the traceroute and try again.",
      );
    else if (
      !source.channel_indices.includes(channel.index) ||
      current?.name !== channel.name ||
      current.radio !== channel.radio
    )
      this.fail("The channel changed. Check your choice and try again.");
    else
      return {
        node_id: this.target,
        source_id: source.id,
        operation: "traceroute",
        epoch: options.epoch,
        channel_index: channel.index,
        ttl_seconds: 300,
        response_timeout_seconds: 60,
      };
    return null;
  }

  /** Nothing goes out by itself: the person asks for the route again. */
  turnedOn(): void {
    this.sendingPaused = false;
    this.error = "Sending is on now.";
  }

  /** Reads the stored answer again. It sends nothing. */
  async read(): Promise<void> {
    if (this.retryStatus) {
      this.retryStatus = false;
      this.phase = "asking";
      await this.checkStatus(null, this.controller.signal);
    } else if (!this.reading) {
      await this.readRoutes(this.controller.signal);
    }
  }

  private async readRoutes(signal: AbortSignal): Promise<void> {
    this.reading = true;
    let found = false;
    let gone = false;
    for (let turn = 0; turn < ROUTE_READS && !found; turn += 1) {
      if (turn) await this.pause(signal);
      if (signal.aborted) return;
      let page: MovementPage | null = null;
      try {
        page = await request<MovementPage>("/workspace/movements", { signal });
      } catch (failure) {
        if (signal.aborted) return;
        if (isUnauthorized(failure)) {
          this.start.onexpired();
          break;
        }
      }
      const answer = page?.movements.find(
        ({ command_id, kind }) =>
          command_id === this.id && (kind === "route" || kind === "answer"),
      );
      found = answer !== undefined;
      gone = page !== null && this.answeredAt < reach(page);
      if (!answer?.routes?.length) continue;
      const names = new Map(page?.nodes.map(({ id, name }) => [id, name]));
      for (const { nodes, native_ids } of answer.routes) {
        nodes.forEach((id, index) => {
          const native = native_ids?.[index];
          if (id && native && !names.get(id)) names.set(id, native);
        });
      }
      this.names = names;
      this.routes = answer.routes;
      this.replay();
    }
    this.unread = found ? "" : gone ? "gone" : "again";
    this.reading = false;
    this.phase = "answered";
  }

  private pause(signal: AbortSignal): Promise<void> {
    return new Promise((resolve) => {
      const timer = setTimeout(done, POLL_MS);
      function done(): void {
        clearTimeout(timer);
        signal.removeEventListener("abort", done);
        resolve();
      }
      signal.addEventListener("abort", done);
    });
  }
}
