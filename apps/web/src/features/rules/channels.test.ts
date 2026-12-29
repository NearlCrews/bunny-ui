import { describe, expect, it } from "vitest";
import { channelChoices, channelNames } from "./channels";

const options = [
  { network_id: "home", index: 0, name: "LongFast" },
  { network_id: "home", index: 1, name: "Kitchen" },
  { network_id: "home", index: 1, name: "Workshop" },
  { network_id: "away", index: 2, name: "Elsewhere" },
];

describe("channels of a rule", () => {
  it("names the channels of its own mesh, with every name that a radio uses", () => {
    expect(channelNames(options, "home")).toEqual({
      0: "LongFast",
      1: "Kitchen or Workshop",
    });
  });

  it("offers the named channels, and keeps a chosen one without a name", () => {
    expect(channelChoices({ 0: "LongFast" }, [5])).toEqual([
      { value: 0, label: "LongFast" },
      { value: 5, label: "Channel 5" },
    ]);
  });

  it("offers every number while no radio reported names", () => {
    expect(channelChoices({}, []).map(({ label }) => label)).toHaveLength(8);
  });
});
