import { describe, expect, it } from "vitest";
import type { Message, MessageNode } from "../../shared/messages-api";
import { buildReplyChains, filterChainMessages, openingWords } from "./chains";

const node = (id: string, name: string): MessageNode => ({
  id,
  name,
  native_id: `!${id.padEnd(8, "0").slice(0, 8)}`,
  own: false,
});

const cedar = node("cedar", "Cedar Ridge");
const birch = node("birch", "Birch Point");
const otter = node("otter", "Otter Cove");

const msg = (
  id: string,
  minute: number,
  changes: Partial<Message> = {},
): Message => ({
  id,
  sequence: minute,
  at: new Date(Date.UTC(2026, 11, 31, 14, minute)).toISOString(),
  sender: cedar,
  outgoing: false,
  origin: "radio",
  text: `Message ${id}`,
  text_state: "stored",
  verified: false,
  conflicting: false,
  tapback: false,
  answers_packet: Boolean(changes.reply_to),
  reply_to: null,
  packet_id: 100 + minute,
  reply_preview: null,
  reactions: [],
  delivery: null,
  decoding: null,
  receptions: [],
  ...changes,
});

describe("reply chains", () => {
  it("builds single-link chains, guards cycles, names chains by sender and first 3 words, and handles unloaded roots", () => {
    const root = msg("m1", 1, {
      sender: otter,
      text: "North ridge repeater held at 82% battery overnight",
    });
    const r1 = msg("m2", 2, {
      sender: birch,
      reply_to: "m1",
      text: "Good to hear.",
    });
    const r2 = msg("m3", 3, {
      sender: cedar,
      reply_to: "m2",
      text: "South bluff dropped too.",
    });
    const standalone = msg("m4", 4, {
      sender: cedar,
      text: "Unrelated weather update",
    });
    const unreceived = msg("m5", 5, {
      sender: birch,
      answers_packet: true,
      reply_to: null,
      text: "Reply to packet never received",
    });

    // Unloaded root with two replies
    const u1 = msg("u1", 10, {
      sender: birch,
      reply_to: "unloaded-root",
      reply_preview: {
        id: "unloaded-root",
        sender: cedar,
        outgoing: false,
        at: new Date(Date.UTC(2026, 11, 30, 23, 14)).toISOString(),
        text: "Footbridge planks at Maple Creek looked loose",
        text_state: "stored",
      },
      text: "I walked out to the bridge.",
    });
    const u2 = msg("u2", 11, {
      sender: otter,
      reply_to: "u1",
      text: "Thanks, bringing spare bolts.",
    });

    // Cycle between c1 and c2
    const c1 = msg("c1", 20, {
      sender: cedar,
      reply_to: "c2",
      text: "Cycle start message here",
    });
    const c2 = msg("c2", 21, {
      sender: birch,
      reply_to: "c1",
      text: "Cycle back message here",
    });

    const all = [root, r1, r2, standalone, unreceived, u1, u2, c1, c2];
    const index = buildReplyChains(all);

    // Loaded chain has 3 messages (root + 2 replies), anchor is root
    const loadedChain = index.byRoot.get("m1");
    expect(loadedChain).toBeDefined();
    expect(loadedChain?.rootLoaded).toBe(true);
    expect(loadedChain?.anchorId).toBe("m1");
    expect(loadedChain?.replyCount).toBe(2);
    expect(loadedChain?.label).toBe("Otter Cove: North ridge repeater…");
    expect(loadedChain?.messages.map((m) => m.id)).toEqual(["m1", "m2", "m3"]);

    // Unloaded root chain uses preview for name, anchor is earliest loaded child
    const unloadedChain = index.byRoot.get("unloaded-root");
    expect(unloadedChain).toBeDefined();
    expect(unloadedChain?.rootLoaded).toBe(false);
    expect(unloadedChain?.anchorId).toBe("u1");
    expect(unloadedChain?.replyCount).toBe(2);
    expect(unloadedChain?.label).toBe("Cedar Ridge: Footbridge planks at…");
    expect(unloadedChain?.messages.map((m) => m.id)).toEqual(["u1", "u2"]);

    // Busiest chain comes first
    expect(index.chains[0]?.rootId).toBe("m1");

    // Unreceived parent (answers_packet without reply_to) is not a chain
    expect(index.byAnchor.has("m5")).toBe(false);

    // Cycle terminates without hanging
    expect(
      index.chains.some((c) => c.messages.some((m) => m.id === "c1")),
    ).toBe(true);

    // Filtering returns only chain messages in chronological order
    expect(filterChainMessages(all, "m1").map((m) => m.id)).toEqual([
      "m1",
      "m2",
      "m3",
    ]);
    expect(filterChainMessages(all, "unloaded-root").map((m) => m.id)).toEqual([
      "u1",
      "u2",
    ]);
    // Unknown chain falls back to full list
    expect(filterChainMessages(all, "missing").length).toBe(all.length);
  });

  it("formats short and missing text in chain labels", () => {
    expect(openingWords("Two words")).toBe("Two words");
    expect(openingWords("One two three")).toBe("One two three");
    expect(openingWords("One two three four")).toBe("One two three…");

    const deletedRoot = msg("d1", 1, {
      sender: cedar,
      text: null,
      text_state: "deleted",
    });
    const reply = msg("d2", 2, {
      sender: birch,
      reply_to: "d1",
      text: "Noted",
    });
    const index = buildReplyChains([deletedRoot, reply]);
    expect(index.byRoot.get("d1")?.label).toBe("Cedar Ridge: Text deleted");
  });
});
