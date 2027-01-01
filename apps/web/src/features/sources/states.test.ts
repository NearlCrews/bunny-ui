import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import type {
  DirectSource,
  SourceHealth,
} from "../../shared/direct-sources-api";
import type { MeshCoreSource } from "../../shared/meshcore-sources-api";
import type { MqttSource } from "../../shared/sources-api";
import { notLive, sourceFacts } from "./facts";
import { fieldProblem, sourceError } from "./source-errors";
import {
  newest,
  type SourceItem,
  sourceKind,
  turned,
  withSaved,
} from "./source-item";
import { sourceState } from "./states";

type Role = MeshCoreSource["settings"]["source_type"];

const radio = (health?: Partial<SourceHealth>, enabled = true): SourceItem => ({
  kind: "meshtastic",
  source: {
    id: "d",
    revision: 3,
    health,
    settings: {
      name: "Attic",
      network_id: "n",
      transport: "tcp",
      endpoint: "radio.example.invalid",
      expected_node_id: "!1234abcd",
      enabled,
    },
  } as DirectSource,
});
const core = (
  source_type: Role,
  health?: Partial<SourceHealth>,
  enabled = true,
): SourceItem => ({
  kind: "meshcore",
  source: {
    id: "c",
    revision: 3,
    health,
    settings: {
      name: "Hill",
      network_id: "n",
      source_type,
      transport: "serial",
      endpoint: "/dev/hill",
      expected_public_key: "4a9f".repeat(16),
      enabled,
    },
  } as MeshCoreSource,
});
const server = (health?: Partial<SourceHealth>): SourceItem => ({
  kind: "server",
  source: {
    id: "m",
    revision: 3,
    client_id: "bunnyui-m",
    credentials_set: true,
    health,
    settings: {
      name: "Region",
      network_id: "n",
      hostname: "mqtt.example.invalid",
      topics: ["a/#"],
      enabled: true,
    },
  } as MqttSource,
});
const label = (item: SourceItem) => sourceState(item).label;

describe("the state of a connection", () => {
  it("never calls a connection ready before the radio answered as expected", () => {
    expect(label(radio({ state: "connecting" }))).toBe("Connecting");
    expect(label(radio({ state: "handshake" }))).toBe("Checking the radio");
    expect(label(radio({ state: "connected" }))).toBe("Connected");
    for (const state of [undefined, "unknown", "stopped", "a_future_state"])
      expect(label(radio({ state })), String(state)).toBe("Unknown");
    expect(label(radio())).toBe("Unknown");
  });

  it("puts a turned off connection before every older report", () => {
    expect(label(radio({ state: "connected" }, false))).toBe("Turned off");
    expect(
      label(core("companion", { code: "radio_identity_mismatch" }, false)),
    ).toBe("Turned off");
  });

  it("says when a server sent nothing, because the topics may be wrong", () => {
    const text = (received: number) =>
      sourceState(server({ state: "subscribed", received })).text;
    expect(text(0)).toContain("check the topics");
    expect(text(3)).not.toContain("check the topics");
  });

  it("does not name another app as the cause when nobody knows it", () => {
    const { text } = sourceState(radio({ state: "contended" }));
    expect(text).toContain("may be using");
  });

  it("does not take an open connection for a working radio", () => {
    expect(
      sourceState(radio({ state: "upstream_unavailable" })).text,
    ).toContain("does not prove");
  });

  it("says why reports do not count as live", () => {
    const pending = radio({ state: "limited", code: "radio_probe_pending" });
    expect(label(pending)).toBe("Connected, with limits");
    expect(sourceState(pending).text).toContain("checking the radio");
    const time = radio({ state: "connected", radio_time_untrusted: true });
    expect(sourceState(time).text).toContain("times that the radio reports");
  });

  it("claims packets of a repeater only after its log showed one", () => {
    const quiet = { state: "connected", traffic_received: 0, received: 9 };
    expect(label(core("repeater_log", quiet))).toBe(
      "Connected, no packets yet",
    );
    const full = { ...quiet, traffic_received: 4 };
    expect(label(core("repeater_log", full))).toBe("Connected");
    // A slow connection can hide the reason, so the count decides.
    expect(
      label(
        core("repeater_log", {
          ...quiet,
          state: "limited",
          code: "transport_slow",
        }),
      ),
    ).toBe("Connected, no packets yet");
    expect(
      label(
        core("repeater_log", {
          ...full,
          state: "limited",
          code: "packet_log_unobserved",
        }),
      ),
    ).toBe("Connected, no packets yet");
    expect(
      sourceState(
        core("repeater_log", { ...quiet, code: "packet_log_invalid" }),
      ).text,
    ).toContain("cannot read");
    expect(
      sourceState(core("repeater_log", { ...full, code: "packet_log_invalid" }))
        .text,
    ).toContain("left out");
  });

  it("puts a wrong key, silence, and a lost connection before an empty log", () => {
    const code = "packet_log_unobserved";
    expect(
      label(core("repeater_log", { state: "identity_mismatch", code })),
    ).toBe("Another radio answered");
    expect(label(core("repeater_log", { state: "unknown", code }))).toBe(
      "Unknown",
    );
    expect(label(core("repeater_log", { state: "disconnected", code }))).toBe(
      "Not connected",
    );
    expect(
      label(
        core("repeater_log", {
          state: "connected",
          code: "collector_heartbeat_missing",
          traffic_received: 4,
        }),
      ),
    ).toBe("Unknown");
  });

  it("says what each kind of MeshCore radio hears", () => {
    const text = (role: Role) =>
      sourceState(core(role, { state: "connected", traffic_received: 1 })).text;
    expect(text("companion")).toContain("a part of the mesh");
    expect(text("repeater_log")).toContain("no signal values");
    expect(text("repeater_status")).toContain("no packets");
  });

  it("covers a server", () => {
    expect(label(server({ state: "subscribed" }))).toBe("Connected");
    expect(label(server({ state: "failed" }))).toBe("Needs attention");
    expect(sourceKind(server())).toBe(
      "MQTT server that BunnyUI reads, without a radio",
    );
  });
});

describe("the details of a connection", () => {
  const values = (item: SourceItem) =>
    new Map(sourceFacts(item, "My mesh").flatMap(({ facts }) => facts));

  it("keeps zero apart from a value that nobody measured", () => {
    expect(
      values(radio({ last_operation_seconds: 0 })).get("Last operation took"),
    ).toBe("0 s");
    expect(values(radio()).get("Last operation took")).toBe("Not measured");
    expect(values(radio()).get("Slow operations")).toBe("Not measured");
  });

  it("shows the whole key, and usual values that the server left out", () => {
    const facts = values(core("repeater_log"));
    expect(facts.get("Expected public key")).toBe("4a9f".repeat(16));
    expect(facts.get("BunnyUI hears")).toContain("stay unknown");
    expect(values(radio()).get("Address")).toBe("radio.example.invalid:4403");
    expect(values(server()).get("Address")).toBe("mqtt.example.invalid:8883");
  });

  it("shows that a sign-in is saved, and nothing of it", () => {
    expect(values(server()).get("Sign-in")).toBe("Saved");
  });

  it("counts what is not live by its reason, and invents nothing", () => {
    expect(
      notLive({
        reception_time_stale: 3,
        new_reason: 2,
        another_reason: 3,
        reception_evidence_absent: 0,
        reception_time_untrusted: Number.NaN,
        unclassified_metadata_payload: -1,
      }),
    ).toEqual([
      ["Old time", "3"],
      ["Other reasons", "5"],
    ]);
    expect(notLive(undefined)).toEqual([]);
  });

  it("tells about requests over MQTT only for a radio that sends them", () => {
    const titles = (item: SourceItem) =>
      sourceFacts(item, "").map(({ title }) => title);
    expect(titles(radio({ mqtt_proxy_state: "disabled" }))).not.toContain(
      "Requests over MQTT",
    );
    expect(titles(radio({ mqtt_proxy_state: "connected" }))).toContain(
      "Requests over MQTT",
    );
  });
});

describe("the list of connections", () => {
  it("keeps every setting when a connection is turned off", () => {
    expect(turned(radio(), false)).toEqual({
      ...radio().source.settings,
      enabled: false,
      revision: 3,
    });
  });

  it("shows a saved change at once, without the password", () => {
    const [saved] = withSaved([server()], "m", 4, {
      ...server().source.settings,
      name: "New name",
      revision: 3,
      credentials: { username: "a", password: "secret" },
    } as Parameters<typeof withSaved>[3]);
    expect(saved?.source).toMatchObject({
      revision: 4,
      settings: { name: "New name" },
    });
    expect(JSON.stringify(saved)).not.toContain("secret");
  });

  it("does not let an older list undo a change", () => {
    const mine = withSaved([radio()], "d", 4, turned(radio(), false));
    expect(newest([radio(), server()], mine)).toEqual([mine[0], server()]);
    const theirs = withSaved(mine, "d", 5, turned(radio(), true));
    expect(newest(theirs, mine)).toEqual(theirs);
  });
});

describe("what the server refuses", () => {
  const refused = (status: number, code: string, detail = "Server words.") =>
    new ApiError(status, code, detail);

  it("points at the field, when there is one", () => {
    expect(fieldProblem(refused(422, "invalid_radio_endpoint"))).toHaveProperty(
      "endpoint",
    );
    expect(
      fieldProblem(refused(409, "secret_reentry_required")),
    ).toHaveProperty("username");
    expect(fieldProblem(refused(409, "source_limit"))).toEqual({});
    expect(fieldProblem(new TypeError("net"))).toEqual({});
  });

  it("keeps different conflicts apart, and the words of the server for others", () => {
    const codes = [
      "radio_ownership_conflict",
      "revision_conflict",
      "fixture_source_active",
      "serial_path_not_allowed",
    ];
    expect(
      new Set(codes.map((code) => sourceError(refused(409, code)))).size,
    ).toBe(4);
    expect(sourceError(refused(409, "source_limit"))).toBe("Server words.");
    expect(sourceError(refused(401, "authentication_required"))).toBe(
      "Server words.",
    );
    expect(sourceError(refused(422, "constructor"))).toBe("Server words.");
  });
});

it("does not show a count of zero that the connection did not report", () => {
  const counts = (health?: Partial<SourceHealth>) =>
    Object.fromEntries(
      sourceFacts(radio(health), "").find(({ title }) => title === "Counts")
        ?.facts ?? [],
    );
  expect(counts({ received: 0 })).toMatchObject({
    "Reports received": "0",
    Decoded: "Not reported",
    "Connected again": "Not reported",
  });
});
