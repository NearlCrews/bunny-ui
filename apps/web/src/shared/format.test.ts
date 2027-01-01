import { describe, expect, it } from "vitest";
import { auditActionLabel, auditResultLabel } from "./audit-labels";
import {
  clockTime,
  connectionLabel,
  dateTime,
  dayLabel,
  evidenceLabel,
  formatDuration,
  packetTypeLabel,
  pluralize,
  shortTime,
  signal,
} from "./format";
import {
  authenticityLabel,
  decodeStateLabel,
  ingestClassLabel,
} from "./record-labels";
import {
  formatTelemetryMetric,
  type TelemetryMetricInput,
  telemetryNameLabel,
} from "./telemetry-format";
import { IMPERIAL, METRIC } from "./units";

const reading = (metric: TelemetryMetricInput, units = METRIC) =>
  formatTelemetryMetric(metric, units);

describe("evidence display boundaries", () => {
  it("does not confuse missing signal with zero", () => {
    expect(signal(null)).toBe("Not reported");
    expect(signal(0)).toBe("+0.0 dB");
    expect(signal(-7.5)).toBe("-7.5 dB");
  });

  it("shows the local time with its zone, and says what is missing or invalid", () => {
    expect(dateTime("2026-12-23T00:00:00Z")).toBe("2026-12-22 19:00:00 EST");
    expect(dateTime("2026-07-01T00:00:00Z")).toBe("2026-06-30 20:00:00 EDT");
    expect(dateTime(null)).toBe("Never");
    expect(dateTime("invalid")).toBe("Unknown");
  });

  it("shows the date for distant times and the year when it differs", () => {
    const now = new Date("2026-06-01T12:00:00");
    expect(shortTime("2026-06-01T13:00:00", now)).toBe("1:00 PM");
    expect(shortTime("2026-06-04T12:00:00", now)).toBe("Thu");
    expect(shortTime("2026-06-15T12:00:00", now)).toBe("Jun 15");
    expect(shortTime("2027-06-15T12:00:00", now, true)).toBe(
      "Jun 15, 2027, 12:00 PM",
    );
    expect(shortTime("2025-12-31T12:00:00", now)).toBe("Dec 31, 2025");
  });

  it("formats clockTime and dayLabel for today, yesterday, this year, and earlier years", () => {
    const now = new Date(2026, 11, 31, 19, 30, 0);
    expect(clockTime(new Date(2026, 11, 31, 19, 49, 0).toISOString())).toBe(
      "7:49 PM",
    );
    expect(dayLabel(new Date(2026, 11, 31, 8, 15, 0).toISOString(), now)).toBe(
      "Today, Dec 31",
    );
    expect(dayLabel(new Date(2026, 11, 30, 23, 55, 0).toISOString(), now)).toBe(
      "Yesterday, Dec 30",
    );
    expect(dayLabel(new Date(2026, 11, 24, 12, 0, 0).toISOString(), now)).toBe(
      "Dec 24",
    );
    expect(dayLabel(new Date(2025, 11, 24, 12, 0, 0).toISOString(), now)).toBe(
      "Dec 24, 2025",
    );
    expect(clockTime("invalid")).toBe("Unknown");
    expect(dayLabel("invalid", now)).toBe("Unknown date");
  });

  it("formats battery percentages, external power, semantic ratios, counts, and SI units cleanly", () => {
    expect(reading({ name: "battery_level", value: 0, unit: "1" })).toEqual({
      display: "0%",
      unit: "%",
    });
    expect(reading({ name: "battery_level", value: 0.72, unit: "1" })).toEqual({
      display: "72%",
      unit: "%",
    });
    expect(reading({ name: "battery_level", value: 1, unit: "1" })).toEqual({
      display: "100%",
      unit: "%",
    });
    expect(reading({ name: "battery_level", value: 1.01, unit: "1" })).toEqual({
      display: "External power",
      detail: "Battery charge unknown",
      unit: "1",
    });
    expect(
      reading({
        name: "battery_level",
        value: null,
        unit: "1",
      }),
    ).toEqual({ display: "Unknown", unit: "1" });
    expect(
      reading({
        name: "external_power",
        value: 1,
        unit: "bool",
      }),
    ).toEqual({
      display: "External power",
      detail: "Battery charge unknown",
      unit: "bool",
    });
    expect(
      reading({
        name: "external_power",
        value: 0,
        unit: "bool",
      }),
    ).toEqual({
      display: "Not on external power",
      unit: "bool",
    });

    expect(
      reading({
        name: "channel_utilization",
        value: 0.1425,
        unit: "1",
      }),
    ).toEqual({ display: "14.25%", unit: "%" });
    expect(reading({ name: "air_util_tx", value: 0.035, unit: "1" })).toEqual({
      display: "3.5%",
      unit: "%",
    });
    expect(
      reading({
        name: "relative_humidity",
        value: 0.62,
        unit: "1",
      }),
    ).toEqual({ display: "62%", unit: "%" });

    // Dimensionless counters stay counts, not multiplied into percentages.
    expect(
      reading({
        name: "packets_received",
        value: 42,
        unit: "1",
      }),
    ).toEqual({ display: "42", unit: "1" });
    expect(reading({ name: "transmit_queue", value: 0, unit: "1" })).toEqual({
      display: "0",
      unit: "1",
    });

    // Radio values have one system.
    expect(reading({ name: "voltage", value: 4.12, unit: "V" })).toEqual({
      display: "4.12 V",
      unit: "V",
    });
  });

  it.each([
    ["temperature", 295.15, "K", "22 °C", "71.6 °F"],
    ["temperature", 273.15, "K", "0 °C", "32 °F"],
    ["temperature", 233.15, "K", "-40 °C", "-40 °F"],
    ["pressure", 101_325, "Pa", "1,013.3 hPa", "29.92 inHg"],
    ["wind_speed", 4.300_000_190_734_863, "m/s", "4.3 m/s", "9.6 mph"],
    ["wind_gust", 0, "m/s", "0 m/s", "0 mph"],
    ["distance", 0.35, "m", "0.35 m", "1.1 ft"],
  ])(
    "shows the reading %s of %d %s in the chosen units",
    (name, value, unit, metric, imperial) => {
      const input = { name, value, unit };
      expect(reading(input).display).toBe(metric);
      expect(reading(input, IMPERIAL).display).toBe(imperial);
    },
  );

  it("shows radio values and unknown readings alike in both systems", () => {
    for (const input of [
      { name: "voltage", value: 3.7, unit: "V" },
      { name: "uptime", value: 60, unit: "s" },
      { name: "relative_humidity", value: 0.62, unit: "1" },
      { name: "temperature", value: null, unit: "K" },
    ])
      expect(reading(input, IMPERIAL)).toEqual(reading(input));
    expect(
      reading({ name: "temperature", value: null, unit: "K" }).display,
    ).toBe("Unknown");
  });

  it("maps internal API labels to readable human text while handling durations and plurals", () => {
    expect(packetTypeLabel("nodeinfo")).toBe("Radio info");
    expect(packetTypeLabel("node_info")).toBe("Radio info");
    expect(packetTypeLabel("neighbor_info")).toBe("Neighbor info");
    expect(packetTypeLabel("grp_txt")).toBe("Group text");
    expect(auditActionLabel("auth.login")).toBe("Sign-in");
    expect(auditActionLabel("auth.credential.create")).toBe("Key created");
    expect(auditResultLabel("completed")).toBe("Completed");
    expect(evidenceLabel("reported_neighbor")).toBe(
      "Named by a radio as its neighbor",
    );
    expect(connectionLabel("mqtt")).toBe("MQTT");
    expect(decodeStateLabel("decrypted_by_hoptrellis")).toBe(
      "Decrypted by BunnyUI",
    );
    expect(decodeStateLabel("encrypted_no_matching_key")).toBe(
      "Encrypted, no matching key",
    );
    expect(authenticityLabel("public_key_verified")).toBe(
      "Proved with its key",
    );
    expect(ingestClassLabel("device_cache")).toBe("Device cache");
    expect(telemetryNameLabel("battery_level")).toBe("Battery charge");
    expect(telemetryNameLabel("external_power")).toBe("Power source");

    expect(pluralize(1, "evidence sample")).toBe("1 evidence sample");
    expect(pluralize(3, "evidence sample")).toBe("3 evidence samples");
    expect(pluralize(1, "copy", "copies")).toBe("1 copy");
    expect(pluralize(2, "copy", "copies")).toBe("2 copies");

    expect(formatDuration(0)).toBe("0 seconds");
    expect(formatDuration(45)).toBe("45 seconds");
    expect(formatDuration(1800)).toBe("30 minutes");
    expect(formatDuration(3600)).toBe("1 hour");
    expect(formatDuration(7200)).toBe("2 hours");
    expect(formatDuration(46800)).toBe("13 hours");
    expect(formatDuration(86400)).toBe("24 hours");
    expect(formatDuration(5400)).toBe("1 hour 30 minutes");
    expect(formatDuration(null)).toBe("unknown");
  });
});
