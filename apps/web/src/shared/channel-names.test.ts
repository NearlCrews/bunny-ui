import { describe, expect, it } from "vitest";
import { channelLabel, channelPhrase } from "./channel-names";

describe("channel names", () => {
  const names = { 0: "LongFast", 1: "Kitchen", 2: "Kitchen" };

  it.each([
    [0, "LongFast", "channel LongFast"],
    [1, "Kitchen (channel 1)", "channel Kitchen (channel 1)"],
    [5, "Channel 5", "channel 5"],
  ])(
    "names channel %i, and uses the number only if it must",
    (index, label, phrase) => {
      expect(channelLabel(index, names)).toBe(label);
      expect(channelPhrase(index, names)).toBe(phrase);
    },
  );

  it("uses the number of a radio that reported no names", () => {
    expect(channelLabel(3)).toBe("Channel 3");
  });
});
