import { describe, expect, it } from "vitest";
import { openedRadio } from "./opened-radio";

const line = (transmitter: string, receiver: string) => ({
  transmitter,
  receiver,
});
const link = { kind: "link", id: "line" } as const;

describe("the radio whose lines count as opened", () => {
  it("is the selected radio, whichever one was open before", () => {
    expect(openedRadio(null, { kind: "node", id: "a" }, null)).toBe("a");
    expect(openedRadio("a", { kind: "node", id: "b" }, null)).toBe("b");
    expect(
      openedRadio("a", { kind: "node", id: "a", tool: "connections" }, null),
    ).toBe("a");
  });

  it("stays while one of its lines is selected, at either end", () => {
    expect(openedRadio("a", link, line("a", "b"))).toBe("a");
    expect(openedRadio("a", link, line("b", "a"))).toBe("a");
  });

  it("ends with a line of other radios, a packet, or no selection", () => {
    expect(openedRadio("a", link, line("b", "c"))).toBeNull();
    expect(openedRadio("a", link, null)).toBeNull();
    expect(openedRadio("a", { kind: "packet", id: "p" }, null)).toBeNull();
    expect(openedRadio("a", null, null)).toBeNull();
  });

  it("is nobody for a line that was opened from a link", () => {
    expect(openedRadio(null, link, line("a", "b"))).toBeNull();
    expect(openedRadio(null, link, null)).toBeNull();
  });
});
