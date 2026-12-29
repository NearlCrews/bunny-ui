import { describe, expect, it } from "vitest";
import { chosenRadio, radioChoices, radioOptions } from "./radio-choice";

describe("picking a radio by its name", () => {
  const nodes = [
    { id: "one", name: "Fictional Ridge" },
    { id: "two", name: "Fictional Barn" },
    { id: "three", name: "Fictional Barn" },
  ];
  const choices = radioChoices(nodes);

  it("adds the ID only to a name that two radios share", () => {
    expect(choices.map(([choice]) => choice)).toEqual([
      "Fictional Ridge",
      "Fictional Barn, two",
      "Fictional Barn, three",
    ]);
  });

  it("finds a radio by its choice, its ID, or its name", () => {
    expect(chosenRadio(choices, "Fictional Barn, three")?.id).toBe("three");
    expect(chosenRadio(choices, "one")?.id).toBe("one");
    expect(chosenRadio(choices, "Fictional Ridge")?.id).toBe("one");
    expect(chosenRadio(choices, "Unknown")).toBeUndefined();
  });

  it("tells two radios with one name apart by the ID that people see", () => {
    const twins = radioChoices([
      { id: "a", name: "Barn", native_id: "!00000001", network_id: "Home" },
      { id: "b", name: "Barn", native_id: "!00000002", network_id: "Home" },
      { id: "c", name: "Barn", native_id: "!00000002", network_id: "Away" },
      { id: "d", name: "Ridge", native_id: "!00000004", network_id: "Home" },
    ]);
    expect(radioOptions(twins)).toEqual([
      ["Barn, !00000001", "Barn", "!00000001"],
      ["Barn, !00000002, Home", "Barn", "!00000002"],
      ["Barn, !00000002, Away", "Barn", "!00000002"],
      ["Ridge", "Ridge", "!00000004"],
    ]);
    expect(chosenRadio(twins, " !00000004 ")?.id).toBe("d");
    expect(chosenRadio(twins, "")).toBeUndefined();
  });
});
