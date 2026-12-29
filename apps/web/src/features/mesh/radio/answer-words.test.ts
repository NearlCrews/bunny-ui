import { describe, expect, it } from "vitest";
import type { Command } from "../../../shared/command-api";
import { METRIC } from "../../../shared/units";
import { answerLines } from "./answer-words";

const NAMES: Record<string, string> = {
  "!00000001": "Attic",
  "!00000002": "Dune",
  "!00000011": "Hill",
  "!00000012": "Ridge",
};
const name = (id: string): string => NAMES[id] ?? id;

function answered(
  operation: string,
  reply: object | null,
  state: Command["state"] = "completed",
): Command {
  return {
    request: {
      operation,
      radio: { physical_id: "!00000001" },
      target: { native_id: "!00000002" },
    },
    state,
    evidence: [
      { kind: "routing_ack" },
      ...(reply ? [{ kind: "reply", packet_type: "other", ...reply }] : []),
    ],
  } as unknown as Command;
}
const lines = (command: Command): string[] =>
  answerLines(command, name, METRIC).map((line) => line.text);
const route = (traceroute: object): string[] =>
  lines(answered("traceroute", { packet_type: "traceroute", traceroute }));

describe("what another radio answered", () => {
  it("lists the radios that it hears, with the best signal first", () => {
    const neighbors = [
      { native_id: 0x12, snr_db: -16.5 },
      { native_id: 0x99, snr_db: 0 },
      { native_id: 0x11, snr_db: 9 },
    ];
    expect(
      lines(answered("request_neighbor_info", { answer: { neighbors } })),
    ).toEqual([
      "It hears 3 radios:",
      "Hill: signal 9 dB, strong",
      "Ridge: signal -16.5 dB, weak",
      "!00000099: signal unknown",
    ]);
    expect(
      lines(answered("request_neighbor_info", { answer: { neighbors: [] } })),
    ).toEqual(["It listed no radios that it hears."]);
  });

  it("says its name, if a position came, and its values", () => {
    expect(
      lines(answered("request_node_info", { answer: { name: "Dune 2" } })),
    ).toEqual(["Its name is Dune 2."]);
    expect(
      lines(answered("request_position", { answer: { has_position: true } })),
    ).toEqual([expect.stringContaining("It sent its position.")]);
    expect(
      lines(answered("request_position", { answer: { has_position: false } })),
    ).toEqual(["It replied without a position."]);
    expect(
      lines(
        answered("request_telemetry", {
          answer: {
            telemetry: [
              { name: "battery_level", value: 0.72, unit: "1" },
              { name: "voltage", value: 3.9, unit: "V" },
            ],
          },
        }),
      ),
    ).toEqual(["Battery charge: 72%", "Voltage: 3.9 V"]);
  });

  it("says that an older answer was not kept, and nothing before an answer", () => {
    expect(lines(answered("request_position", {}))).toEqual([
      "The reply was not saved. Ask again to see it.",
    ]);
    expect(lines(answered("request_position", null, "no_response"))).toEqual(
      [],
    );
    expect(lines(answered("direct_text", null))).toEqual([]);
  });

  it("puts a route in words with its signals", () => {
    expect(
      route({
        forward: [],
        forward_snr_db: [5.5],
        reverse: [0x11],
        reverse_snr_db: [4, -2],
      }),
    ).toEqual([
      "There: Directly",
      "Signal 5.5 dB, strong",
      "Back: Hill",
      "Dune to Hill: signal 4 dB, strong",
      "Hill to Attic: signal -2 dB",
    ]);
  });

  it("names MQTT in place of a signal that nobody could measure", () => {
    expect(
      route({
        forward: [],
        forward_snr_db: [null],
        forward_mqtt: [true],
        reverse: [],
        reverse_snr_db: [3],
        reverse_mqtt: [],
      }),
    ).toEqual(["There: Over MQTT", "Back: Directly", "Signal 3 dB, strong"]);
  });

  it("keeps an unknown way back, and an unproven end, apart from a direct route", () => {
    expect(
      route({ forward: [0x11, 0xffffffff], reverse: [], reverse_snr_db: [] }),
    ).toEqual([
      "There: Hill, then 1 unknown radio, then the rest is unknown",
      "Signal unknown",
      "Back: unknown",
    ]);
  });
});
