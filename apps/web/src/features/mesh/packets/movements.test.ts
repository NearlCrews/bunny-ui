import { describe, expect, it } from "vitest";
import {
  flightOf,
  hopOwners,
  type Movement,
  movementDetail,
  movementTitle,
  type Radios,
  routeLegs,
  routeSignals,
  routeWords,
} from "./movements";

const names: Record<string, string> = {
  own: "Harbor Light",
  truck: "Sam's truck",
  seal: "Boathouse",
  hill: "Cadillac Summit",
  lake: "Echo Lake",
  lost: "Sam Pocket",
};
const radios: Radios = {
  name: (id) => names[id] ?? id,
  own: (id) => id === "own",
  place: (id) => (id === "lost" ? "none" : names[id] ? "placed" : "hidden"),
};

function movement(extra: Partial<Movement>): Movement {
  return {
    id: "packet",
    kind: "message",
    at: "2026-12-26T12:00:00Z",
    network_id: "net",
    sender: "truck",
    destination: null,
    to_everyone: true,
    ...extra,
  };
}
const heard = (
  receiver: string,
  direct = true,
  unknown_hops: number | null = null,
) => ({ receiver, direct, unknown_hops, evidence: "local_reception" });
const way = (
  direction: "forward" | "reverse",
  nodes: (string | null)[],
  complete = true,
) => ({ direction, nodes, complete });

const say = (extra: Partial<Movement>): string =>
  movementTitle(movement(extra), radios);
const detail = (extra: Partial<Movement>): string =>
  movementDetail(movement(extra), radios);

describe("paths and their records", () => {
  it("points from the own radio to the one that a rule asked, until the answer", () => {
    const asked: Partial<Movement> = {
      id: "command",
      kind: "route_request",
      sender: "own",
      destination: "seal",
      to_everyone: false,
      command_id: "command",
      by_rule: true,
    };
    expect(flightOf(movement(asked))).toEqual({
      id: "command",
      traced: true,
      origin: "own",
      steps: [],
      asks: "seal",
    });
    expect(detail({ ...asked, destination: "lost" })).toBe("No position");
    const answer = flightOf(
      movement({ kind: "answer", sender: "seal", command_id: "command" }),
    );
    expect(answer).toMatchObject({ answers: "command" });
    expect(answer.asks).toBeUndefined();
    // Another radio traced a route by itself, so nothing waits here.
    const other = { ...asked, sender: "truck", command_id: null };
    expect(flightOf(movement(other)).asks).toBeUndefined();
  });

  it.each<[string, Partial<Movement>, string[][], string]>([
    [
      "heard directly",
      { hearings: [heard("own")] },
      [["truck > own"]],
      "Heard directly",
    ],
    [
      "heard after hops",
      { hearings: [heard("own", false, 2)] },
      [["truck ? own"]],
      "Through 2 unknown radios",
    ],
    [
      "heard after hops that nobody counted",
      { hearings: [heard("own", false)] },
      [["truck ? own"]],
      "May have come through other radios",
    ],
    [
      "heard by several radios at the same time",
      { hearings: [heard("own"), heard("hill"), heard("lake", false, 1)] },
      [["truck > own", "truck > hill", "truck ? lake"]],
      "Heard directly by 2 radios",
    ],
    [
      "a traced route in its order, with a hop that did not name itself",
      {
        kind: "route",
        sender: "seal",
        destination: "own",
        to_everyone: false,
        hearings: [heard("own")],
        routes: [
          way("forward", ["own", "hill", "seal"]),
          way("reverse", ["seal", null, "lake", "own"]),
        ],
      },
      [["own > hill"], ["hill > seal"], ["seal ? lake"], ["lake > own"]],
      "Through Cadillac Summit",
    ],
    [
      "a traced route that ends early",
      {
        kind: "route",
        sender: "seal",
        destination: "own",
        routes: [way("forward", ["own", "hill", null], false)],
      },
      [["own > hill"]],
      "Through Cadillac Summit, then 1 unknown radio, then the rest is unknown",
    ],
    ["received over MQTT", { internet_only: true }, [], "Over MQTT"],
    [
      "a traced route over MQTT",
      {
        kind: "route",
        sender: "seal",
        destination: "own",
        routes: [{ ...way("forward", ["own", "seal"]), mqtt: [true] }],
      },
      [["own > seal"]],
      "Over MQTT",
    ],
    [
      "a gateway heard it directly",
      { hearings: [heard("hill")] },
      [["truck > hill"]],
      "Heard directly by Cadillac Summit",
    ],
    [
      "sent by the own radio, and not reported yet",
      { sender: "own" },
      [],
      "To everyone",
    ],
    [
      "an unknown sender",
      { sender: null, hearings: [heard("own")] },
      [],
      "Heard directly",
    ],
  ])("%s", (_name, record, steps, words) => {
    expect(
      flightOf(movement(record)).steps.map((step) =>
        step.map((leg) => `${leg.from} ${leg.known ? ">" : "?"} ${leg.to}`),
      ),
    ).toEqual(steps);
    expect(detail(record)).toBe(words);
  });

  it("starts a ring at the radio that sent, or that asked for the route", () => {
    expect(flightOf(movement({})).origin).toBe("truck");
    expect(flightOf(movement({ sender: null })).origin).toBeNull();
    expect(
      flightOf(
        movement({
          kind: "route",
          sender: "seal",
          routes: [way("forward", ["own", "seal"])],
        }),
      ).origin,
    ).toBe("own");
  });

  it("moves only the new part when another radio reports the packet later", () => {
    const first = movement({ hearings: [heard("own")] });
    const later = movement({ hearings: [heard("own"), heard("hill")] });
    expect(flightOf(later, first)).toEqual({
      id: "packet",
      origin: null,
      steps: [[{ from: "truck", to: "hill", known: true }]],
    });
    expect(flightOf(first, first).steps).toEqual([]);
  });

  it("says why a path is missing", () => {
    expect(detail({ sender: "lost", hearings: [heard("own")] })).toBe(
      "Heard directly. No position",
    );
    expect(detail({ sender: "other", hearings: [heard("own")] })).toBe(
      "Heard directly. Not on the map",
    );
  });
});

describe("titles", () => {
  it.each<[Partial<Movement>, string]>([
    [{}, "Sam's truck sent a message"],
    [{ sender: null }, "An unknown radio sent a message"],
    [{ sender: "own" }, "You sent a message"],
    [
      { destination: "own", to_everyone: false },
      "Sam's truck sent you a message",
    ],
    [
      { destination: "seal", to_everyone: false },
      "Sam's truck sent a message to Boathouse",
    ],
    [{ sender: "own", by_rule: true }, "A rule sent a message"],
    [
      {
        kind: "route_request",
        sender: "own",
        destination: "seal",
        to_everyone: false,
      },
      "You asked Boathouse for the route",
    ],
    [
      {
        kind: "route_request",
        sender: "own",
        destination: "seal",
        to_everyone: false,
        by_rule: true,
      },
      "A rule asked Boathouse for the route",
    ],
    [
      { kind: "route", sender: "seal", destination: "truck" },
      "Sam's truck found a route to Boathouse",
    ],
    [
      { kind: "route", sender: "seal", destination: "own" },
      "You found a route to Boathouse",
    ],
    [{ kind: "route", sender: null }, "A route was traced"],
    [{ kind: "appeared" }, "Sam's truck is new here"],
    [
      { kind: "appeared", heard_before: "2026-12-26T04:59:00Z" },
      "Sam's truck is back after 7 hours",
    ],
    [
      {
        kind: "request",
        sender: "own",
        destination: "seal",
        to_everyone: false,
        operation: "request_position",
      },
      "You asked Boathouse for its position",
    ],
    [{ kind: "answer", sender: "seal" }, "Boathouse answered"],
  ])("%j", (record, title) => {
    expect(say(record)).toBe(title);
  });
});

it("names a direct route, and counts neighbors that nobody named together", () => {
  const name = radios.name;
  expect(routeWords(way("forward", ["own", "seal"]), name)).toBe("Directly");
  expect(
    routeWords(way("forward", ["own", null, null, "lake", "seal"]), name),
  ).toBe("2 unknown radios, then Echo Lake");
});

it("names MQTT for a hop that no radio heard, in place of a signal", () => {
  const only = { ...way("forward", ["own", "seal"]), snr_db: [null] };
  expect(routeWords({ ...only, mqtt: [true] }, radios.name)).toBe("Over MQTT");
  expect(routeSignals({ ...only, mqtt: [true] }, radios.name)).toEqual([]);
  expect(
    routeSignals(
      {
        ...way("forward", ["own", "hill", "seal"]),
        snr_db: [null, null],
        mqtt: [false, true],
      },
      radios.name,
    ),
  ).toEqual([
    {
      text: "Harbor Light to Cadillac Summit: signal unknown",
      mqtt: false,
      unnamed: false,
    },
    {
      text: "Cadillac Summit to Boathouse: over MQTT",
      mqtt: true,
      unnamed: false,
    },
  ]);
});

it.each<[string, (string | null)[], (number | null)[], boolean[]]>([
  ["between named radios", ["own", "hill", "seal"], [4, 5], [false, false]],
  [
    "on each side of an unnamed one",
    ["own", null, "hill", "seal"],
    [4, null, 5],
    [true, true, false],
  ],
  ["past an unnamed one without signals", ["own", null, "seal"], [], [true]],
])("knows a hop %s", (_, nodes, snr_db, unnamed) => {
  expect(
    routeSignals({ ...way("forward", nodes), snr_db }, radios.name).map(
      (hop) => hop.unnamed,
    ),
  ).toEqual(unnamed);
});

it("gives each hop of a route the color of its named ends", () => {
  const route = way("forward", ["own", "hill", null, "lake", "seal"]);
  expect(hopOwners(route, radios.own, "seal")).toEqual([
    "own",
    "other",
    "other",
    "opened",
  ]);
});

it("marks only the hops over MQTT, and not a hop past an unknown radio", () => {
  const route = {
    ...way("forward", ["own", "hill", null, "lake", "seal"]),
    snr_db: [4, null, null, null],
    mqtt: [false, true, true, true],
  };
  expect(routeLegs(route)).toEqual([
    { from: "own", to: "hill", known: true, first: true, snr_db: 4 },
    { from: "hill", to: "lake", known: false, transportUnknown: true },
    { from: "lake", to: "seal", known: true, mqtt: true },
  ]);
});

it.each<[string, (string | null)[], (number | null)[] | undefined, string[]]>([
  ["one hop", ["own", "seal"], [6], ["Signal 6 dB, strong"]],
  ["a middle signal", ["own", "seal"], [-8.25], ["Signal -8.25 dB"]],
  ["no report", ["own", "seal"], undefined, ["Signal unknown"]],
  ["nothing known", ["own", "hill", "seal"], [null, null], ["Signal unknown"]],
  [
    "several hops",
    ["own", null, "seal"],
    [-20, null],
    [
      "Harbor Light to 1 unknown radio: signal -20 dB, weak",
      "1 unknown radio to Boathouse: signal unknown",
    ],
  ],
])("says the signal of %s", (_, nodes, snr_db, words) => {
  expect(
    routeSignals(
      { ...way("forward", nodes), ...(snr_db ? { snr_db } : {}) },
      radios.name,
    ).map(({ text }) => text),
  ).toEqual(words);
});
