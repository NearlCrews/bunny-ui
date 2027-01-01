import { describe, expect, it } from "vitest";
import type { Message } from "../../shared/messages-api";
import {
  cleanReactionInput,
  groupReactions,
  hasOwnReaction,
  validateReactionInput,
} from "./reactions";

function makeReaction(id: string, changes: Partial<Message> = {}): Message {
  return {
    id,
    sequence: 1,
    at: "2026-12-31T19:45:00Z",
    sender: {
      id: `sender-${id}`,
      name: `Radio ${id}`,
      native_id: "!00000001",
      own: false,
    },
    outgoing: false,
    origin: "radio",
    text: "👍",
    text_state: "stored",
    verified: false,
    conflicting: false,
    tapback: true,
    answers_packet: true,
    reply_to: "m1",
    delivery: null,
    decoding: null,
    receptions: [],
    ...changes,
  };
}

describe("grouped message reactions", () => {
  it("groups reactions by text, marks own reactions, excludes canceled, and enforces 16-byte custom limit", () => {
    const reactions = [
      makeReaction("r1", { text: "👍", outgoing: true }),
      makeReaction("r2", { text: "👍", conflicting: true }),
      makeReaction("r3", { text: "❤️" }),
      makeReaction("r4", {
        text: "😂",
        outgoing: true,
        delivery: {
          command_id: "cmd-4",
          source_id: "s1",
          state: "canceled",
          reason: null,
          changed_at: "2026-12-31T19:45:00Z",
        },
      }),
      makeReaction("r5", { text: null, text_state: "deleted" }),
    ];

    const groups = groupReactions(reactions);
    expect(groups.map((g) => [g.label, g.items.length, g.mine])).toEqual([
      ["👍", 2, true],
      ["❤️", 1, false],
      ["Text deleted", 1, false],
    ]);
    expect(groups[0]?.hasConflict).toBe(true);
    expect(groups[2]?.hasText).toBe(false);

    expect(hasOwnReaction(reactions, "👍")).toBe(true);
    expect(hasOwnReaction(reactions, "❤️")).toBe(false);
    expect(hasOwnReaction(reactions, "😂")).toBe(false);

    expect(cleanReactionInput("  ⛵\r\n ")).toBe("⛵");
    expect(validateReactionInput("")).toMatchObject({
      valid: false,
      tooLong: false,
    });
    expect(validateReactionInput("1234567890123456")).toEqual({
      text: "1234567890123456",
      bytes: 16,
      tooLong: false,
      valid: true,
    });
    expect(validateReactionInput("12345678901234567")).toMatchObject({
      bytes: 17,
      tooLong: true,
      valid: false,
    });
    // A 25-byte ZWJ family emoji exceeds the 16-byte tapback limit.
    expect(validateReactionInput("👨‍👩‍👧‍👦")).toMatchObject({
      bytes: 25,
      tooLong: true,
      valid: false,
    });
  });

  it("keeps refused and expired own reactions separate from sent counts and allows retrying them", () => {
    const reactions = [
      makeReaction("r-other", { text: "👍", outgoing: false }),
      makeReaction("r-refused", {
        text: "👍",
        outgoing: true,
        delivery: {
          command_id: "cmd-refused",
          source_id: "s1",
          state: "refused",
          reason: "radio_busy",
          changed_at: "2026-12-31T19:45:00Z",
        },
      }),
      makeReaction("r-expired", {
        text: "❤️",
        outgoing: true,
        delivery: {
          command_id: "cmd-expired",
          source_id: "s1",
          state: "expired",
          reason: null,
          changed_at: "2026-12-31T19:45:00Z",
        },
      }),
      makeReaction("r-unknown", {
        text: "😂",
        outgoing: true,
        delivery: {
          command_id: "cmd-unknown",
          source_id: "s1",
          state: "unknown",
          reason: null,
          changed_at: "2026-12-31T19:45:00Z",
        },
      }),
    ];

    const groups = groupReactions(reactions);
    expect(
      groups.map((g) => [g.label, g.items.length, g.mine, g.failed]),
    ).toEqual([
      ["👍", 1, false, false],
      ["👍", 1, false, true],
      ["❤️", 1, false, true],
      ["😂", 1, true, false],
    ]);

    expect(hasOwnReaction(reactions, "👍")).toBe(false);
    expect(hasOwnReaction(reactions, "❤️")).toBe(false);
    expect(hasOwnReaction(reactions, "😂")).toBe(true);
  });
});
