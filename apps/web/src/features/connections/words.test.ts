import { describe, expect, it } from "vitest";
import type { FoundRadio, RadioCheck } from "../../shared/radio-setup-api";
import { areaOf, likelyRegion, REGIONS, regionOf } from "./regions";
import {
  type Condition,
  condition,
  failure,
  heard,
  lookAlike,
  radioDetail,
  radioTitle,
  wayOf,
} from "./words";

const check = (
  transport: "serial" | "ble" | "tcp",
  state: string,
  code: string | null = null,
): RadioCheck => ({
  id: "check-1",
  state,
  code,
  address: { transport, endpoint: "made-up", port: 4403, baudrate: 115_200 },
  created_at: "2026-12-24T12:00:00Z",
  expires_at: "2026-12-24T12:15:00Z",
});

describe("a found radio", () => {
  it("tells one radio from another by what each way knows", () => {
    const radio = { endpoint: "10.0.0.7", name: "Made up", port: 4403 };
    expect(
      radioDetail({ ...radio, transport: "serial", serial_ending: "4C1F" }),
    ).toBe("Serial ends in 4C1F");
    expect(
      radioDetail({
        ...radio,
        transport: "serial",
        serial_ending: "4C1F",
        port_name: "ttyACM0",
      }),
    ).toBe("Port ttyACM0, serial ends in 4C1F");
    expect(
      radioDetail({ ...radio, transport: "serial", port_name: "ttyUSB0" }),
    ).toBe("Port ttyUSB0");
    expect(radioDetail({ ...radio, transport: "serial" })).toBe(
      "No serial number",
    );
    expect(radioDetail({ ...radio, transport: "tcp" })).toBe("10.0.0.7");
    for (const [signal, text] of [
      [-50, "Very close"],
      [-70, "Nearby"],
      [-90, "Weak signal"],
      [null, "Weak signal"],
    ] as const)
      expect(radioDetail({ ...radio, transport: "ble", signal })).toBe(text);
  });

  const board = (
    name: string,
    extra: Partial<FoundRadio> = {},
  ): FoundRadio => ({
    endpoint: "made-up",
    transport: "serial",
    name,
    ...extra,
  });

  it("has the name of its connection, and says whether that is on", () => {
    const off = board("ESP32 board", { source_name: "Harbor Light" });
    expect(radioTitle(off)).toBe("Harbor Light");
    expect(radioDetail(off)).toBe("Connection turned off, ESP32 board");
    const on = { ...off, source_id: "source-1" };
    expect(radioTitle(on)).toBe("Harbor Light");
    expect(radioDetail(on)).toBe("Already connected, ESP32 board");
    expect(radioTitle(board("ESP32 board"))).toBe("ESP32 board");
  });

  it("knows when two boards that can be picked look the same", () => {
    const one = board("ESP32 board");
    expect(lookAlike([one, board("ESP32 board")])).toBe(true);
    expect(lookAlike([one, board("RAK4631")])).toBe(false);
    // A name of its own tells it apart, and a connected one is no choice.
    expect(lookAlike([one, { ...one, source_name: "Harbor Light" }])).toBe(
      false,
    );
    expect(lookAlike([one, { ...one, source_id: "source-1" }])).toBe(false);
  });
});

describe("a failure", () => {
  // The codes of backend/src/bunnyui/domain/radio_setup.py.
  it.each([
    "radio_unavailable",
    "radio_not_allowed",
    "radio_in_use",
    "radio_no_answer",
    "radio_already_connected",
    "unsupported_firmware",
    "bluetooth_code_wrong",
    "bluetooth_code_late",
    "bluetooth_pairing_failed",
  ])("explains %s in its own words", (code) => {
    const unknown = failure(check("ble", "failed", "something_new"));
    expect(failure(check("ble", "failed", code))).not.toEqual(unknown);
  });

  it("speaks of a cable only for a radio on USB", () => {
    for (const code of ["radio_unavailable", "radio_no_answer"]) {
      const { text } = failure(check("tcp", "failed", code));
      expect(text).not.toMatch(/cable|USB/);
    }
    expect(
      failure(check("serial", "failed", "radio_unavailable")).text,
    ).toMatch(/cable/);
  });

  it("does not call a canceled attempt a failure of the radio", () => {
    expect(failure(check("serial", "canceled")).title).toBe(
      "You stopped this attempt",
    );
    expect(failure(check("serial", "canceled")).text).toBe(
      "Nothing was saved or changed.",
    );
    // The computer remembers a radio that it paired with before the person stopped.
    expect(failure(check("ble", "canceled")).text).toMatch(/may stay paired/);
  });
});

describe("a connection", () => {
  it.each<[string | undefined, Condition]>([
    ["connected", "connected"],
    ["subscribed", "connected"],
    // It works, and lost some reports.
    ["limited", "connected"],
    [undefined, "connecting"],
    ["handshake", "connecting"],
    ["disabled", "off"],
    ["identity_mismatch", "lost"],
  ])("reads the state %s as %s", (state, expected) => {
    expect(condition(state)).toBe(expected);
  });

  it("promises no radios that nobody has heard yet", () => {
    expect(heard(0)).not.toMatch(/\d/);
    expect(heard(1)).not.toMatch(/\d/);
    expect(heard(7)).toContain("7 radios");
  });

  it("knows the way of every transport", () => {
    expect((["serial", "ble", "tcp"] as const).map(wayOf)).toEqual([
      "usb",
      "bluetooth",
      "network",
    ]);
  });
});

describe("the region of a mesh", () => {
  it("proposes one from the time zone", () => {
    expect(likelyRegion("Europe/Berlin")).toBe("EU_868");
    expect(likelyRegion("Europe/Kyiv")).toBe("UA_868");
    expect(likelyRegion("Pacific/Auckland")).toBe("ANZ");
    expect(likelyRegion("America/Detroit")).toBe("US");
    expect(likelyRegion("Made/Up")).toBe("US");
  });

  it("reads it back from a saved topic", () => {
    for (const [id] of REGIONS)
      expect(regionOf([`msh/${id}/2/e/LongFast/#`])).toBe(id);
    expect(regionOf(["msh/US/bayarea/2/e/#"])).toBe("US");
    expect(regionOf(["private/#"])).toBeNull();
    expect(regionOf([])).toBeNull();
  });

  it("reads the area back, and none for a whole region", () => {
    expect(areaOf(["msh/US/MI/2/e/LongFast/#"])).toBe("MI");
    expect(areaOf(["msh/EU_868/DE/S-H/2/e/LongFast/#"])).toBe("DE/S-H");
    expect(areaOf(["msh/US/2/e/LongFast/#"])).toBe("");
    expect(areaOf(["msh/US/+/2/e/LongFast/#"])).toBe("");
    expect(areaOf(["msh/US/#"])).toBe("");
    expect(areaOf([])).toBe("");
  });
});
