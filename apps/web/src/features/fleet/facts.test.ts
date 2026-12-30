import { describe, expect, it } from "vitest";
import type { FleetRadio } from "../../../../../contracts/foundation-client/types.gen";
import { firmwareLabel, pathLabel, reportedTime } from "./facts";

const source = {
  source_id: "orchard",
  source_name: "Orchard",
  kind: "observation",
  transport: "mqtt",
  state: null,
  reported_at: null,
} as const;
const target: FleetRadio = {
  id: "field",
  name: "Field",
  protocol: "meshtastic",
  network_id: "test-mesh",
  native_id: null,
  last_heard_at: null,
  sources: [source],
  firmware_reports: [],
};

describe("saved fleet facts", () => {
  it("distinguishes unknown and conflicting versions from a single reported version", () => {
    const reports = (...versions: string[]) =>
      versions.map((version, i) => ({
        version,
        source_id: `fictional-${i}`,
        reported_at: null,
      }));
    expect(firmwareLabel(target)).toBe("Unknown");
    expect(
      firmwareLabel({
        ...target,
        firmware_reports: reports("demo.1", "demo.1"),
      }),
    ).toBe("demo.1");
    expect(
      firmwareLabel({
        ...target,
        firmware_reports: reports("demo.1", "demo.2"),
      }),
    ).toBe("Reports differ");
    expect(reportedTime(null)).toBe("Unknown");
  });
  it("applies a connection state only to the bound target", () => {
    expect(pathLabel({ ...source, state: "connected" })).toBe(
      "Observed via Orchard (MQTT)",
    );
    expect(pathLabel({ ...source, transport: "serial", via_mqtt: true })).toBe(
      "Observed via Orchard (USB cable, via MQTT)",
    );
    expect(
      pathLabel({
        ...source,
        kind: "connection",
        transport: "serial",
        state: "upstream_unavailable",
      }),
    ).toBe("Orchard (USB cable, Disconnected)");
  });
});
