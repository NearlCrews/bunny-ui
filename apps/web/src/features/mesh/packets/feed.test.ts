import { expect, it } from "vitest";
import type {
  Movement,
  MovementPage,
} from "../../../../../../contracts/foundation-client/types.gen";
import { mergeMovements, movementNames, ruleArrivals } from "./feed";

const NOW = Date.parse("2026-12-26T12:00:00Z");
const packet = (id: string, seconds: number, receivers: string[] = []) =>
  ({
    id,
    kind: "message",
    at: new Date(NOW - seconds * 1_000).toISOString(),
    network_id: "net",
    sender: "truck",
    destination: null,
    to_everyone: true,
    hearings: receivers.map((receiver) => ({
      receiver,
      direct: true,
      unknown_hops: null,
      evidence: "local_reception",
    })),
  }) satisfies Movement;
const page = (...movements: Movement[]): MovementPage => ({
  cursor: new Date(NOW).toISOString(),
  movements,
  nodes: [],
  truncated: false,
});

it("plays new packets from the oldest, and leaves older ones to the list", () => {
  const { movements, arrivals } = mergeMovements(
    [],
    page(packet("new", 1), packet("recent", 29), packet("old", 31)),
  );
  expect(movements.map(({ id }) => id)).toEqual(["new", "recent", "old"]);
  expect(arrivals.map(({ movement }) => movement.id)).toEqual([
    "recent",
    "new",
  ]);
});

it("replaces a repeated packet, and plays it only for a new receiver", () => {
  const known = [packet("a", 5, ["own"])];
  expect(mergeMovements(known, page(packet("a", 6, ["own"]))).arrivals).toEqual(
    [],
  );
  const next = mergeMovements(known, page(packet("a", 6, ["own", "hill"])));
  expect(next.movements).toHaveLength(1);
  expect(next.movements[0]?.hearings).toHaveLength(2);
  expect(next.arrivals).toMatchObject([{ earlier: { id: "a" } }]);
});

it("expires movements and their labels as the server window advances", () => {
  const recent = packet("recent", 0, ["hill"]);
  const old = { ...packet("old", 1), sender: "old-radio" };
  const next = { ...page(), cursor: new Date(NOW + 15 * 60_000).toISOString() };
  const { movements, arrivals } = mergeMovements([recent, old], next);
  expect(movements).toEqual([recent]);
  expect(arrivals).toEqual([]);
  expect(
    movementNames(
      movements,
      new Map([
        ["old-radio", "Old"],
        ["truck", "Truck"],
      ]),
      [{ id: "hill", name: "Hill" }],
    ),
  ).toEqual(
    new Map([
      ["truck", "Truck"],
      ["hill", "Hill"],
    ]),
  );
  expect(
    mergeMovements(movements, {
      ...next,
      cursor: new Date(NOW + 16 * 60_000).toISOString(),
    }).movements,
  ).toEqual([]);
});

it("keeps the newest 50", () => {
  const many = Array.from({ length: 60 }, (_, index) =>
    packet(String(index), index),
  );
  const { movements } = mergeMovements(
    many.slice(10),
    page(...many.slice(0, 10)),
  );
  expect(movements).toHaveLength(50);
  expect(movements[0]?.id).toBe("0");
});

it("keeps the order of the server for packets of the same moment", () => {
  const { movements } = mergeMovements(
    [],
    page(packet("c", 5), packet("b", 5), packet("a", 5)),
  );
  expect(movements.map(({ id }) => id)).toEqual(["c", "b", "a"]);
});

it("plays only recent rule requests and their matched answers while packets are off", () => {
  const trace = {
    ...packet("trace", 25),
    kind: "route_request",
    command_id: "trace",
    by_rule: true,
  } satisfies Movement;
  const request = {
    ...trace,
    ...packet("request", 24),
    kind: "request",
    command_id: "request",
  } satisfies Movement;
  const { movements, arrivals } = mergeMovements(
    [],
    page(
      { ...trace, id: "route", kind: "route", at: packet("route", 3).at },
      { ...request, id: "answer", kind: "answer", at: packet("answer", 4).at },
      { ...trace, id: "other-answer", kind: "answer", command_id: "other" },
      { ...trace, id: "rule-message", kind: "message" },
      { ...trace, id: "manual", command_id: "manual", by_rule: false },
      { ...trace, id: "unmatched", command_id: null },
      {
        ...trace,
        id: "tardy",
        command_id: "tardy",
        at: packet("tardy", 31).at,
      },
      request,
      trace,
    ),
  );
  expect(
    ruleArrivals(arrivals, movements).map(({ movement }) => movement.id),
  ).toEqual(["trace", "request", "answer", "route"]);
});
