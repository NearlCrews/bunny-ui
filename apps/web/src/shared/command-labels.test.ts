import { expect, it } from "vitest";
import { operationLabel, operations, outcomeLabel } from "./command-labels";

it("offers only diagnostics to an operator, and still names rule messages", () => {
  expect(operations.map((item) => item.value)).not.toContain("channel_tapback");
  expect(operationLabel("channel_tapback")).toBe("Emoji reaction");
  expect(operationLabel("channel_text")).toBe("Channel message");
  expect(operationLabel("direct_text")).toBe("Direct message");
});

it("never presents silence on a channel as a failed delivery", () => {
  expect(outcomeLabel("no_response", "channel_reply")).toBe(
    "Sent, no delivery confirmation",
  );
  expect(outcomeLabel("no_response", "traceroute")).toBe("No reply");
  expect(outcomeLabel("outcome_unknown", "channel_reply")).toBe(
    "May have been sent",
  );
});
