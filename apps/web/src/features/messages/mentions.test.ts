import { describe, expect, it } from "vitest";
import type { Conversation, MessageNode } from "../../shared/messages-api";
import type { Snapshot } from "../../shared/types";
import { namedText, namesByNetwork, textParts, withNodes } from "./mentions";

const node = (native_id: string, name: string): MessageNode => ({
  id: `node-${native_id}`,
  native_id,
  short_name: null,
  name,
  own: false,
});
const names = withNodes(undefined, [
  node("!0000a101", "Pine Ridge"),
  node("!0000A102", "Mill Relay"),
  node("!0000a103", "!0000a103"),
  node("!0000a104", "  "),
]);

describe("mentions", () => {
  it("shows a known radio by its name, and keeps every other text", () => {
    expect(namedText("@!0000a101 and @!0000A102, hello", names)).toBe(
      "@Pine Ridge and @Mill Relay, hello",
    );
    for (const text of [
      "@!0000a1ff is not known",
      "@!0000a103 has no name, and @!0000a104 neither",
      "@!0000a1012 is longer than an ID",
      "!0000a101 without the sign",
      "",
    ])
      expect(namedText(text, names)).toBe(text);
  });

  it("keeps a name with markup or from right to left as plain text", () => {
    const odd = withNodes(names, [
      node("!0000a105", "<b>Camp</b>"),
      node("!0000a106", "גבעה"),
    ]);
    expect(textParts("@!0000a105@!0000a106", odd)).toEqual([
      { text: "@<b>Camp</b>", mention: true, hit: false },
      { text: "@גבעה", mention: true, hit: false },
    ]);
  });

  it("marks what a search found beside a mention and in its ID, not in its name", () => {
    expect(textParts("Ridge @!0000a101 calls", names, ["ridge"])).toEqual([
      { text: "Ridge", hit: true },
      { text: " ", hit: false },
      { text: "@Pine Ridge", mention: true, hit: false },
      { text: " calls", hit: false },
    ]);
    expect(textParts("@!0000a101 calls", names, ["a101"])).toEqual([
      { text: "@Pine Ridge", mention: true, hit: true },
      { text: " calls", hit: false },
    ]);
  });

  it("knows a radio only in its own network", () => {
    const snapshot = {
      nodes: [
        {
          protocol: "meshtastic",
          network_id: "north",
          native_id: "!0000a101",
          short_name: null,
          name: "Pine Ridge",
        },
        {
          protocol: "meshcore",
          network_id: "south",
          native_id: "!0000a101",
          short_name: null,
          name: "Another protocol",
        },
      ],
    } as unknown as Snapshot;
    const conversations = [
      {
        network_id: "south",
        nodes: [node("!0000a102", "Mill Relay")],
        latest: { sender: node("!0000a107", "Lake Station") },
      },
    ] as unknown as Conversation[];
    const networks = namesByNetwork(snapshot, conversations);
    expect([...(networks.get("north") ?? [])]).toEqual([
      ["!0000a101", "Pine Ridge"],
    ]);
    expect([...(networks.get("south") ?? [])]).toEqual([
      ["!0000a102", "Mill Relay"],
      ["!0000a107", "Lake Station"],
    ]);
    expect(namesByNetwork(null, []).size).toBe(0);
  });
});
