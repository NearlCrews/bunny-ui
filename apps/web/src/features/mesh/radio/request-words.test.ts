import { expect, it } from "vitest";
import type { CommandEvidence } from "../../../../../../contracts/foundation-client/types.gen";
import type { Command } from "../../../shared/command-api";
import {
  hopId,
  isUnderway,
  isWaiting,
  mergeRequests,
  newestNeighborReply,
  reasonWords,
  requestTitle,
  signalList,
  stateWords,
} from "./request-words";

const command = (id: string, state: Command["state"] = "completed"): Command =>
  ({ request: { id }, state }) as Command;

it("uses the latest neighbor reply and excludes invalid and zero-signal entries", () => {
  const completed = {
    request: { id: "1", operation: "request_neighbor_info" },
    state: "completed",
  } as Command;
  const reply: CommandEvidence = {
    kind: "reply",
    observed_at: "2026-12-24T12:00:00Z",
    source_id: "fixture-radio",
    generation: 1,
    network_id: "fixture-network",
    request_packet_id: 17,
    origin_id: "!12345678",
    destination_id: "!87654321",
    ingest_class: "live",
    answer: {
      neighbors: [
        { native_id: 12, snr_db: -3 },
        { native_id: 13, snr_db: 0 },
        { native_id: 0xffffffff, snr_db: 4 },
      ],
    },
  };
  const answered = { ...completed, evidence: [reply] };
  const empty: Command = {
    ...completed,
    evidence: [
      {
        ...reply,
        observed_at: "2026-12-24T13:00:00Z",
        answer: { neighbors: [] },
      },
    ],
  };
  expect(newestNeighborReply([completed])).toBeNull();
  expect(newestNeighborReply([answered, completed])?.heard).toEqual(
    new Set(["!0000000c"]),
  );
  expect(newestNeighborReply([empty, answered])?.heard.size).toBe(0);
});

it("explains why a request is not possible, and never shows a code", () => {
  expect(reasonWords("no_verified_radio_session")).toBe(
    "It is not connected now.",
  );
  expect(reasonWords("mqtt_channel_unverified")).toBe(
    reasonWords("mqtt_command_path_unverified"),
  );
  expect(reasonWords("something_new")).not.toContain("_");
  expect(reasonWords(null)).toBe("");
});

it("says what is known about a request, and what is not", () => {
  expect(stateWords({ state: "outcome_unknown" })).toMatch(
    /^It may or may not/,
  );
  expect(stateWords({ state: "no_response" })).toContain(
    "may still be working",
  );
  expect(
    stateWords({ state: "rejected", reason: "radio_channel_disabled" }),
  ).toBe("Not sent. It does not use this channel now.");
  expect(stateWords({ state: "rejected" })).toBe("Not sent.");
});

it("reads a request again until its result is final", () => {
  expect(isWaiting("queued")).toBe(true);
  expect(isWaiting("dispatched")).toBe(false);
  expect(isUnderway("transmitted")).toBe(true);
  for (const state of ["completed", "no_response", "outcome_unknown"] as const)
    expect(isUnderway(state)).toBe(false);
});

it("names what was asked for", () => {
  expect(requestTitle("request_position")).toBe("Its position");
  expect(requestTitle("direct_text")).toBe("Direct message");
});

it("shows a relay that nobody named, and a signal that is not known", () => {
  expect(hopId(0)).toBeNull();
  expect(signalList([4.5, null])).toBe("4.5 dB, unknown");
  expect(signalList([4.5, null], [false, true])).toBe("4.5 dB, over MQTT");
  expect(signalList()).toBe("Not reported");
});

it("keeps older requests, but never hides a gap", () => {
  const ids = (list: Command[]) => list.map((item) => item.request.id);
  const kept = mergeRequests(
    [command("3"), command("2", "canceled")],
    [command("2", "queued"), command("1")],
  );
  expect(ids(kept.commands)).toEqual(["3", "2", "1"]);
  expect(kept.commands[1]?.state).toBe("canceled");
  expect(kept.startsOver).toBe(false);
  const apart = mergeRequests([command("9")], [command("2"), command("1")]);
  expect(ids(apart.commands)).toEqual(["9"]);
  expect(apart.startsOver).toBe(true);
});
