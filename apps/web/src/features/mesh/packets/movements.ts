import type {
  Movement,
  RoutePath,
} from "../../../../../../contracts/foundation-client/types.gen";
import type { LineOwner } from "../../../rendering/contracts";
import type { Flight, Leg } from "../../../rendering/flight";
import { lineOwner } from "../../../rendering/line-look";
import { requested } from "../../../shared/command-labels";
import { sentenceCase } from "../../../shared/format";
import {
  longSpan,
  OVER_MQTT,
  secondsBetween,
  signalWords,
} from "../radio-words";

export type { Movement, RoutePath };

/** What the words need to know about the radios. */
export interface Radios {
  name: (id: string) => string;
  /** One of the person's own radios. */
  own: (id: string) => boolean;
  /** Where a radio is: on the map, without a position, or not in this view. */
  place: (id: string) => "placed" | "none" | "hidden";
}

const count = (value: number, one: string, many: string): string =>
  `${value.toLocaleString("en-US")} ${value === 1 ? one : many}`;

const unknownRadios = (value: number): string =>
  count(value, "unknown radio", "unknown radios");

/** The hops of one direction. Radios that nobody named become one unknown hop. */
export function routeLegs(route: RoutePath): Leg[] {
  const legs: Leg[] = [];
  let from: string | null = null;
  let known = true;
  for (let index = 0; index < route.nodes.length; index++) {
    const node = route.nodes[index];
    if (node == null) {
      known = false;
      continue;
    }
    if (from !== null && from !== node) {
      const mqtt = known && route.mqtt?.[index - 1];
      const signal = known && !mqtt ? route.snr_db?.[index - 1] : undefined;
      const leg: Leg = { from, to: node, known };
      if (!legs.length) leg.first = true;
      if (!known) leg.transportUnknown = true;
      if (mqtt) leg.mqtt = true;
      if (signal != null) leg.snr_db = signal;
      legs.push(leg);
    }
    from = node;
    known = true;
  }
  return legs;
}

/** The ways on which other radios are known to have received a packet. */
function hearingLegs(movement: Movement): Leg[] {
  const { sender } = movement;
  if (!sender) return [];
  return (movement.hearings ?? [])
    .filter(({ receiver }) => receiver !== sender)
    .map(({ receiver, direct }) => ({
      from: sender,
      to: receiver,
      known: direct,
    }));
}

/** The radio that BunnyUI asked, for a person or for a rule. */
const askedRadio = ({
  kind,
  command_id,
  destination,
  to_everyone,
}: Movement): string | null =>
  command_id && !to_everyone && (kind === "route_request" || kind === "request")
    ? destination
    : null;

const legKey = (leg: Leg): string => `${leg.from}\n${leg.to}`;

function flightSteps(movement: Movement): Leg[][] {
  const routes = movement.routes ?? [];
  return routes.length
    ? routes.flatMap((route) => routeLegs(route).map((leg) => [leg]))
    : [hearingLegs(movement)];
}

/**
 * Turn the records of one packet into movement. An answered trace says which way
 * it went, so its own reception adds nothing. When another radio reports a packet
 * later, only the new part moves.
 */
export function flightOf(movement: Movement, earlier?: Movement): Flight {
  const steps = flightSteps(movement);
  const identity = {
    id: movement.id,
    ...(movement.kind === "route_request" || movement.routes?.length
      ? { traced: true as const }
      : {}),
  };
  if (earlier) {
    const shown = new Set(flightSteps(earlier).flat().map(legKey));
    return {
      ...identity,
      origin: null,
      steps: steps
        .map((step) => step.filter((leg) => !shown.has(legKey(leg))))
        .filter((step) => step.length),
    };
  }
  const asks = askedRadio(movement);
  return {
    ...identity,
    origin: movement.routes?.[0]?.nodes[0] ?? movement.sender,
    steps: steps.filter((step) => step.length),
    ...(asks ? { asks } : {}),
    ...(movement.command_id && movement.command_id !== movement.id
      ? { answers: movement.command_id }
      : {}),
  };
}

export function movementTitle(movement: Movement, radios: Radios): string {
  const { kind, sender, destination, operation } = movement;
  const own = sender !== null && radios.own(sender);
  const who = sender === null ? "An unknown radio" : radios.name(sender);
  const target =
    destination === null || movement.to_everyone
      ? null
      : radios.own(destination)
        ? "you"
        : radios.name(destination);
  const asker = movement.by_rule ? "A rule" : own ? "You" : who;
  switch (kind) {
    case "message":
      if (movement.by_rule)
        return target ? `A rule wrote to ${target}` : "A rule sent a message";
      if (target === "you" && !own) return `${who} sent you a message`;
      return `${own ? "You" : who} sent a message${target ? ` to ${target}` : ""}`;
    case "route_request":
      return target
        ? `${asker} asked ${target} for the route`
        : `${asker} asked for a route`;
    case "route":
      // The answer travels back, so its destination is the one who asked.
      if (destination === null || sender === null) return "A route was traced";
      return `${movement.by_rule ? "A rule" : radios.own(destination) ? "You" : radios.name(destination)} found a route to ${own ? "you" : who}`;
    case "appeared":
      return movement.heard_before
        ? `${who} is back after ${longSpan(secondsBetween(movement.heard_before, movement.at))}`
        : `${who} is new here`;
    case "request":
      return `${asker} asked ${target ?? "the mesh"} for ${requested[operation ?? ""] ?? "an answer"}`;
    case "answer":
      return `${who} answered`;
  }
}

/** The one hop of this direction went over MQTT, so no radio heard the other one. */
const onlyMqtt = (route: RoutePath): boolean =>
  route.mqtt?.length === 1 && route.mqtt[0] === true;

/** The radios between the ends of one direction, in words. */
export function routeWords(
  route: RoutePath,
  name: (id: string) => string,
): string {
  if (onlyMqtt(route)) return OVER_MQTT;
  const between = route.nodes.slice(1, route.complete ? -1 : undefined);
  const parts: string[] = [];
  let unnamed = 0;
  const flush = (): void => {
    if (unnamed) parts.push(unknownRadios(unnamed));
    unnamed = 0;
  };
  for (const node of between) {
    if (node === null) unnamed += 1;
    else {
      flush();
      parts.push(name(node));
    }
  }
  flush();
  if (!route.complete) parts.push("the rest is unknown");
  return parts.length ? parts.join(", then ") : "Directly";
}

export interface HopSignal {
  text: string;
  mqtt: boolean;
  /** A radio at one end is not named, so the map draws a question there. */
  unnamed: boolean;
}

/** Whose line each hop is on the map. Unnamed radios are inside a hop, and own nothing. */
export const hopOwners = (
  { nodes }: RoutePath,
  isOwn: (id: string) => boolean,
  opened: string,
): LineOwner[] =>
  nodes.slice(1).map((_, index) => {
    const from = nodes.slice(0, index + 1).findLast((id) => id !== null);
    const to = nodes.slice(index + 1).find((id) => id !== null);
    return lineOwner([from ?? null, to ?? null], isOwn, opened);
  });

/** The signal of each hop of one direction. One hop needs no names. */
export function routeSignals(
  route: RoutePath,
  name: (id: string) => string,
): HopSignal[] {
  if (onlyMqtt(route)) return [];
  const signals = route.snr_db ?? [];
  const overMqtt = (index: number): boolean => route.mqtt?.[index] === true;
  if (!signals.some((snr, index) => snr !== null || overMqtt(index)))
    return [
      {
        text: "Signal unknown",
        mqtt: false,
        unnamed: route.nodes.includes(null),
      },
    ];
  if (signals.length === 1)
    return [
      {
        text: sentenceCase(signalWords(signals[0] ?? null)),
        mqtt: false,
        unnamed: route.nodes.includes(null),
      },
    ];
  const nameAt = (index: number): string => {
    const node = route.nodes[index];
    return node ? name(node) : unknownRadios(1);
  };
  return signals.map((snr, index) => {
    const mqtt = overMqtt(index);
    return {
      text: `${sentenceCase(nameAt(index))} to ${nameAt(index + 1)}: ${mqtt ? "over MQTT" : signalWords(snr)}`,
      mqtt,
      unnamed: !route.nodes[index] || !route.nodes[index + 1],
    };
  });
}

function howHeard(movement: Movement, radios: Radios): string {
  const route = movement.routes?.[0];
  if (route) {
    const words = routeWords(route, radios.name);
    return words === "Directly" || words === OVER_MQTT
      ? words
      : `Through ${words}`;
  }
  if (movement.internet_only) return OVER_MQTT;
  const hearings = movement.hearings ?? [];
  const direct = hearings.filter((hearing) => hearing.direct);
  const [only] = direct;
  if (only && direct.length === 1)
    return radios.own(only.receiver)
      ? "Heard directly"
      : `Heard directly by ${radios.name(only.receiver)}`;
  if (only) return `Heard directly by ${direct.length} radios`;
  if (hearings.length) {
    const hops = hearings
      .map((hearing) => hearing.unknown_hops)
      .filter((value) => value !== null);
    // Without a count, nothing says that another radio passed it on.
    return hops.length
      ? `Through ${unknownRadios(Math.min(...hops))}`
      : "May have come through other radios";
  }
  if (movement.to_everyone) return "To everyone";
  return "";
}

/** The one line below the title. It also says why a path is missing on the map. */
export function movementDetail(movement: Movement, radios: Radios): string {
  const how = howHeard(movement, radios);
  const ends = new Set(
    flightSteps(movement).flatMap((step) =>
      step.flatMap((leg) => [leg.from, leg.to]),
    ),
  );
  if (movement.sender) ends.add(movement.sender);
  const asks = askedRadio(movement);
  if (asks) ends.add(asks);
  let missing = "";
  for (const end of ends) {
    const place = radios.place(end);
    if (place === "none") {
      missing = "No position";
      break;
    }
    if (place === "hidden") missing = "Not on the map";
  }
  return [how, missing].filter(Boolean).join(". ");
}
