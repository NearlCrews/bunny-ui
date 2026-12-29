import { expect, it } from "vitest";
import {
  heardRadios,
  heardWithin,
  heardWords,
  wideRange,
} from "./heard-within";
import type { Workspace } from "./types";

const UNTIL = "2026-12-28T12:00:00Z";
const node = (id: string, last_heard: string | null, more = {}) => ({
  id,
  last_heard,
  ...more,
});
const link = (transmitter: string, receiver: string) => ({
  id: `${transmitter}-${receiver}`,
  transmitter,
  receiver,
  reporter: receiver,
});
const data = {
  fixture: true,
  range: { since: "2026-12-27T12:00:00Z", until: UNTIL },
  nodes: [
    node("own", null, { own_source_id: "source-1" }),
    node("new", "2026-12-28T11:00:00Z"),
    node("old", "2026-12-28T10:59:59Z"),
    node("never", null),
    node("place", "2026-12-28T11:30:00Z", { context_only: true }),
  ],
  links: [link("new", "own"), link("old", "own")],
  statistics: { nodes: 4 },
} as unknown as Workspace;

it("hides quiet radios and their links, and keeps a person's own radio", () => {
  const shown = heardWithin(data, 1);
  expect(shown.nodes.map(({ id }) => id)).toEqual(["own", "new", "place"]);
  expect(shown.links.map(({ id }) => id)).toEqual(["new-own"]);
  expect(shown.statistics.nodes).toBe(2);
});

it("leaves out nothing at any time", () => {
  expect(heardRadios(data.nodes, data, 0)).toHaveLength(5);
});

it("says the time in words", () => {
  expect([0, 1, 24, 72].map(heardWords)).toEqual([
    "any time",
    "last hour",
    "last 24 hours",
    "last 3 days",
  ]);
});

it("asks for an earlier start only for more than a day", () => {
  expect(wideRange(24, "", data)).toBe("");
  expect(wideRange(72, "since=2026-12-01T00:00:00Z", data)).toBe("");
  const query = new URLSearchParams(wideRange(72, "protocol=meshtastic", data));
  expect(query.get("since")).toBe("2026-12-25T12:00:00.000Z");
  expect(query.get("until")).toBe("2026-12-28T12:00:00.000Z");
});
