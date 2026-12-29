import { describe, expect, it } from "vitest";
import type { Snapshot } from "../../shared/types";
import { connectionLine } from "./connection";
import { summarizeCollectionHealth } from "./workspace-context";

type Source = Snapshot["sources"][number];

function line(states: Record<string, string>, fixture = false) {
  const snapshot = {
    cursor: "epoch:1",
    occurred_at: "2026-12-26T12:00:00Z",
    fixture,
    nodes: [],
    links: [],
    sources: Object.entries(states).map(
      ([name, state]) => ({ id: name, name, state }) as Source,
    ),
  } as Snapshot;
  return connectionLine(snapshot, summarizeCollectionHealth(snapshot));
}

describe("the notice about the person's own connections", () => {
  it("stays empty while everything works or nothing is set up", () => {
    expect(line({ Attic: "connected", Broker: "subscribed" }).text).toBe("");
    expect(line({}).text).toBe("");
    expect(line({ Attic: "connected", Spare: "disabled" }).text).toBe("");
    // It works, and lost some reports.
    expect(line({ Attic: "connected", Broker: "limited" }).text).toBe("");
  });

  it("names one lost radio and says what to do", () => {
    expect(line({ Attic: "retrying", Broker: "subscribed" })).toEqual({
      text: "Attic is disconnected",
      detail: "Check its cable or its network. BunnyUI keeps trying.",
      href: "/sources",
      action: "Help me fix it",
      lost: true,
    });
  });

  it("counts several lost connections instead of listing them", () => {
    expect(line({ Attic: "retrying", Broker: "failed" })).toMatchObject({
      text: "2 connections are lost",
      lost: true,
    });
  });

  it("does not call a connection lost that is only starting", () => {
    const starting = line({ Attic: "connecting", Broker: "subscribed" });
    expect(starting.text).toBe("Connecting to Attic");
    expect(starting.lost).toBeUndefined();
    expect(line({ Attic: "connecting", Broker: "retrying" }).text).toBe(
      "Broker is disconnected",
    );
  });

  it("says when every connection is turned off, and when the data is made up", () => {
    expect(line({ Attic: "disabled" })).toMatchObject({
      text: "Your connections are turned off",
      action: "Open Connections",
      lost: true,
    });
    expect(line({ Attic: "simulated" }, true)).toEqual({
      text: "Demonstration with fictional data. No radio is connected.",
    });
  });
});
