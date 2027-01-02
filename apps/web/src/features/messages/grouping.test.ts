import { describe, expect, it } from "vitest";
import type { Message } from "../../shared/messages-api";
import { buildThreadRows } from "./grouping";

function makeMessage(
  id: string,
  at: Date,
  changes: Partial<Message> = {},
): Message {
  return {
    id,
    sequence: 1,
    at: at.toISOString(),
    sender: {
      id: "node-a",
      name: "Cedar Ridge",
      native_id: "!00000001",
      short_name: null,
      own: false,
    },
    outgoing: false,
    origin: "radio",
    text: `Body ${id}`,
    text_state: "stored",
    verified: false,
    conflicting: false,
    tapback: false,
    answers_packet: false,
    reply_to: null,
    delivery: null,
    decoding: null,
    receptions: [],
    packet_id: null,
    reply_preview: null,
    to_you: false,
    reactions: [],
    ...changes,
  };
}

describe("message day dividers and sender grouping", () => {
  it("inserts day dividers on local date boundaries", () => {
    const rows = buildThreadRows([
      makeMessage("m1", new Date(2026, 11, 30, 23, 58, 0)),
      makeMessage("m2", new Date(2026, 11, 31, 0, 1, 0)),
      makeMessage("m3", new Date(2026, 11, 31, 0, 2, 0)),
    ]);
    expect(rows.map((row) => row.showDayDivider)).toEqual([true, true, false]);
    expect(rows.map((row) => row.grouped)).toEqual([false, false, true]);
  });

  it("groups same-sender messages within 5 minutes and breaks on replies or unread divider", () => {
    const base = new Date(2026, 11, 31, 12, 0, 0);
    const atMin = (minutes: number) =>
      new Date(base.valueOf() + minutes * 60_000);
    const other = {
      id: "node-b",
      name: "Otter Cove",
      native_id: "!00000002",
      short_name: null,
      own: false,
    };

    const rows = buildThreadRows(
      [
        makeMessage("m1", atMin(0)),
        makeMessage("m2", atMin(3)),
        makeMessage("m3", atMin(9)),
        makeMessage("m4", atMin(10), { answers_packet: true, reply_to: "m1" }),
        makeMessage("m5", atMin(11)),
        makeMessage("m6", atMin(12), { sender: other }),
        makeMessage("m7", atMin(13), { sender: other }),
        makeMessage("m8", atMin(14), { sender: other, outgoing: true }),
        makeMessage("m9", atMin(15), { sender: other, outgoing: true }),
      ],
      { firstUnreadId: "m7" },
    );

    expect(rows.map((row) => [row.message.id, row.grouped])).toEqual([
      ["m1", false],
      ["m2", true],
      ["m3", false],
      ["m4", false],
      ["m5", true],
      ["m6", false],
      ["m7", false],
      ["m8", false],
      ["m9", false],
    ]);
    expect(rows.find((row) => row.message.id === "m7")?.showUnreadDivider).toBe(
      true,
    );

    const focused = buildThreadRows(
      [makeMessage("m1", atMin(0)), makeMessage("m2", atMin(1))],
      { chainFocused: true },
    );
    expect(focused.map((row) => row.grouped)).toEqual([false, false]);
  });
});
