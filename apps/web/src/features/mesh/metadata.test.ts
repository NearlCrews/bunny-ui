import { describe, expect, it } from "vitest";
import { telemetryTime } from "./labels";

describe("collected telemetry age", () => {
  it("keeps fallback delivery time from implying a recent measurement", () => {
    expect(
      telemetryTime({
        received_at: "2026-12-23T12:00:00Z",
        age_unknown: true,
      }),
    ).toBe("Reported age unknown");
    expect(telemetryTime({ received_at: null })).toBe("Reported age unknown");
  });

  it("shows an available live receipt time with its time zone", () => {
    expect(
      telemetryTime({
        received_at: "2026-12-23T12:00:00Z",
        age_unknown: false,
      }),
    ).toBe("2026-12-23 07:00:00 EST");
  });
});
