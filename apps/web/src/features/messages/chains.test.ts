import { describe, expect, it } from "vitest";
import type { Message } from "../../shared/messages-api";
import { findExchanges, openingWords } from "./chains";

const msg = (id: string, minute: number, reply_to: string | null = null) =>
  ({
    id,
    sequence: minute,
    at: new Date(Date.UTC(2026, 11, 31, 14, minute)).toISOString(),
    reply_to,
  }) as Message;

const ids = (messages: readonly Message[]) =>
  Object.fromEntries(
    [...findExchanges(messages)].map(([id, members]) => [
      id,
      members.map((message) => message.id),
    ]),
  );

describe("exchanges", () => {
  it("collects every message that leads back to the same first one", () => {
    const all = [
      msg("first", 1),
      msg("answer", 2, "first"),
      msg("other", 3),
      msg("second-answer", 4, "first"),
      msg("answer-to-answer", 5, "answer"),
    ];
    expect(ids(all)).toEqual({
      first: ["first", "answer", "second-answer", "answer-to-answer"],
    });
    expect(findExchanges(all)).toBe(findExchanges(all));
  });

  it("starts at the earliest loaded message when the first one is not loaded", () => {
    expect(
      ids([
        msg("one", 1, "not-loaded"),
        msg("two", 2, "not-loaded"),
        msg("three", 3, "one"),
      ]),
    ).toEqual({ one: ["one", "three"] });
  });

  it("keeps the order of the conversation when an answer has an earlier time", () => {
    expect(ids([msg("answer", 1, "first"), msg("first", 2)])).toEqual({
      first: ["answer", "first"],
    });
  });

  it("leaves out messages that answer each other", () => {
    expect(ids([msg("one", 1, "two"), msg("two", 2, "one")])).toEqual({});
  });

  it("shortens the opening words", () => {
    expect(openingWords("Two words")).toBe("Two words");
    expect(openingWords("One two  three")).toBe("One two three");
    expect(openingWords("One two three four")).toBe("One two three…");
    expect(openingWords("")).toBe("");
  });
});
