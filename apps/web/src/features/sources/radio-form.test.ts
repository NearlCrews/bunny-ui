import { describe, expect, it } from "vitest";
import type { DirectSource } from "../../shared/direct-sources-api";
import type { MeshCoreSource } from "../../shared/meshcore-sources-api";
import { nativeIdentityError, publicKeyError } from "./identity";
import {
  radioBody,
  radioDraft,
  radioProblems,
  takesRadio,
  transportsOf,
} from "./radio-form";

const KEY = "4a9f1c2e7b8d0356e1a4c9f2d8b706319e2c5a4f8b1d0e7362a9c4f1e8b3d502";
const networks = [
  { id: "old", name: "Old", protocol: "meshtastic" },
  { id: "core", name: "Core", protocol: "meshcore" },
];
const direct = (settings: Partial<DirectSource["settings"]> = {}) =>
  ({
    id: "d",
    revision: 3,
    settings: {
      name: "Attic",
      network_id: "old",
      transport: "tcp",
      endpoint: "radio.example.invalid",
      expected_node_id: "!1234abcd",
      enabled: true,
      ...settings,
    },
  }) as DirectSource;
const core = (settings: Partial<MeshCoreSource["settings"]> = {}) =>
  ({
    id: "c",
    revision: 5,
    settings: {
      name: "Hill",
      network_id: "core",
      source_type: "companion",
      transport: "serial",
      endpoint: "/dev/hill",
      expected_public_key: KEY,
      enabled: true,
      ...settings,
    },
  }) as MeshCoreSource;

describe("the form of a radio", () => {
  it("starts with sensible answers and the mesh of the same kind", () => {
    expect(radioDraft("meshcore", null, networks)).toMatchObject({
      role: "companion",
      networkId: "core",
      port: "5000",
      operation: "15",
      handshake: "90",
      perSecond: "100",
    });
    expect(radioDraft("meshtastic", null, networks)).toMatchObject({
      networkId: "old",
      port: "4403",
    });
    // Without a mesh of this kind, the form makes one.
    expect(radioDraft("meshcore", null, []).networkId).toBe("");
  });

  it("stores a new radio turned off, and without sending over MQTT", () => {
    const draft = {
      ...radioDraft("meshtastic", null, networks),
      commandRadio: true,
      proxy: true,
      identity: " !1234ABCD ",
      endpoint: " radio.example.invalid ",
    };
    const body = radioBody("meshtastic", draft, null);
    expect(body).toMatchObject({
      enabled: false,
      mqtt_command_radio: false,
      mqtt_proxy_enabled: false,
      expected_node_id: "!1234abcd",
      endpoint: "radio.example.invalid",
    });
    expect(body).not.toHaveProperty("revision");
  });

  it("sends the saved server address while its switch is off", () => {
    const source = direct({ mqtt_proxy_broker: "mqtt.example.invalid:8883" });
    const draft = {
      ...radioDraft("meshtastic", source, networks),
      broker: "mqtt://wrong",
    };
    expect(radioBody("meshtastic", draft, source)).toMatchObject({
      mqtt_proxy_enabled: false,
      mqtt_proxy_broker: "mqtt.example.invalid:8883",
    });
  });

  it("keeps every other setting, the state, and the revision of a saved radio", () => {
    const source = direct({
      port: 4500,
      mqtt_command_radio: true,
      mqtt_proxy_enabled: true,
      mqtt_proxy_broker: "mqtt.example.invalid:8883",
      ingress_per_second: 40,
    });
    const draft = {
      ...radioDraft("meshtastic", source, networks),
      name: "New",
    };
    expect(radioBody("meshtastic", draft, source)).toMatchObject({
      ...source.settings,
      name: "New",
      revision: 3,
    });
    const repeater = core({ source_type: "repeater_log", baudrate: 57600 });
    expect(
      radioBody(
        "meshcore",
        radioDraft("meshcore", repeater, networks),
        repeater,
      ),
    ).toMatchObject({ ...repeater.settings, revision: 5 });
  });

  it("does not let a hidden field of another way stop the save", () => {
    const draft = {
      ...radioDraft("meshcore", core(), networks),
      port: "nonsense",
    };
    expect(radioProblems("meshcore", draft)).toEqual({});
    expect(radioBody("meshcore", draft, null).port).toBe(5000);
    const tcp = { ...draft, transport: "tcp" as const, baudrate: 9600 };
    expect(radioProblems("meshcore", tcp).port).toBe(
      "Enter a whole number from 1 to 65535.",
    );
    expect(radioBody("meshcore", { ...tcp, port: "1" }, null).baudrate).toBe(
      115200,
    );
  });

  it("offers Bluetooth only where it works", () => {
    expect(transportsOf("meshcore", "companion")).toContain("ble");
    expect(transportsOf("meshtastic", "companion")).toContain("ble");
    expect(transportsOf("meshcore", "repeater_log")).not.toContain("ble");
    expect(transportsOf("meshcore", "repeater_status")).not.toContain("ble");
  });

  it("checks the times, and how they fit together", () => {
    const check = (operation: string, handshake: string) =>
      radioProblems("meshcore", {
        ...radioDraft("meshcore", core(), networks),
        operation,
        handshake,
      });
    expect(check("2.5", "15")).toEqual({});
    expect(check("1", "301")).toEqual({
      operation: "Enter a number from 2 to 60.",
      handshake: "Enter a number from 15 to 300.",
    });
    expect(check("", "90").operation).toBeTruthy();
    expect(check("60", "30").handshake).toContain("Wait at least as long");
  });
});

describe("who must answer", () => {
  it("accepts only the ID of one Meshtastic radio", () => {
    expect(nativeIdentityError(" !1234ABCD ")).toBe("");
    for (const wrong of [
      "Attic",
      "1234abcd",
      "!1234",
      "!00000000",
      "!FFFFFFFF",
    ])
      expect(nativeIdentityError(wrong), wrong).toBeTruthy();
  });

  it("accepts only a full MeshCore public key", () => {
    expect(publicKeyError(` ${KEY.toUpperCase()} `)).toBe("");
    for (const wrong of ["!1234abcd", KEY.slice(0, 12), "Hill", "0".repeat(64)])
      expect(publicKeyError(wrong), wrong).toBeTruthy();
  });
});

describe("whether the radio must be free", () => {
  const body = (source: DirectSource | MeshCoreSource, change: object) =>
    ({ ...source.settings, ...change }) as Parameters<typeof takesRadio>[0];

  it("asks when a radio is turned on, or when another one is going to be used", () => {
    const off = direct({ enabled: false });
    expect(takesRadio(body(off, { enabled: true }), off)).toBe(true);
    for (const change of [
      { endpoint: "other.example.invalid" },
      { port: 4500 },
      { expected_node_id: "!00000001" },
      { transport: "ble" },
    ])
      expect(
        takesRadio(body(direct(), change), direct()),
        JSON.stringify(change),
      ).toBe(true);
    expect(
      takesRadio(body(core(), { source_type: "repeater_log" }), core()),
    ).toBe(true);
    expect(takesRadio(body(core(), { baudrate: 9600 }), core())).toBe(true);
  });

  it("does not ask for other changes, or for a radio that stays off", () => {
    expect(
      takesRadio(
        body(direct(), { name: "New", port: 4403, baudrate: 115200 }),
        direct(),
      ),
    ).toBe(false);
    expect(takesRadio(body(direct(), { enabled: false }), direct())).toBe(
      false,
    );
    expect(takesRadio(body(direct(), { enabled: false }), null)).toBe(false);
  });
});
