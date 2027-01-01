import { expect, it } from "vitest";
import type { Publication } from "../../shared/publications-api";
import type { VirtualNode } from "../../shared/virtual-nodes-api";
import {
  appFacts,
  defaultName,
  freePort,
  MAX_NAME,
  nodeFacts,
  phoneAddresses,
  problemText,
  reach,
  requestLabel,
  stateLabel,
  stateLine,
  virtualNodeDraft,
} from "./virtual-nodes";

const node = (changes: Partial<VirtualNode> = {}): VirtualNode => ({
  id: "one",
  revision: 3,
  settings: { name: "Fictional endpoint", source_id: "radio" },
  ...changes,
});
const session = (id: string) => ({
  id,
  address: null,
  connected_at: "2026-12-24T12:00:00Z",
  ready: true,
});

it("starts a new draft turned off, for apps on the local network", () => {
  expect(virtualNodeDraft(null, "radio", 4404)).toEqual({
    name: "",
    source_id: "radio",
    port: 4404,
    target_node_id: null,
    enabled: false,
    lan: true,
    tailnet: false,
    max_sessions: 8,
    can_send: true,
  });
  // What is stored never opens a network by itself.
  expect(virtualNodeDraft(node()).lan).toBe(false);
});

it("makes a name from any radio that the service accepts", () => {
  expect(defaultName("Harbor Light")).toBe("Harbor Light at home");
  expect(defaultName("x".repeat(200))).toHaveLength(MAX_NAME);
});

it("offers only addresses that a phone can use", () => {
  const listening = (...addresses: string[]) =>
    node({ status: { state: "listening", addresses } });
  const of = (item: VirtualNode, page = "bunny.example") =>
    phoneAddresses(item, [], page).map(({ host, port }) => `${host} ${port}`);
  expect(of(listening("127.0.0.1:4403", "[::1]:4403"))).toEqual([]);
  expect(of(listening("127.0.0.1:4403", "192.0.2.10:4403"))).toEqual([
    "192.0.2.10 4403",
  ]);
  // A container listens on every address and does not know the one outside it.
  expect(of(listening("0.0.0.0:4403"))).toEqual(["bunny.example 4403"]);
  expect(of(listening("0.0.0.0:4403"), "localhost")).toEqual([" 4403"]);
  const name = {
    id: "name",
    revision: 1,
    virtual_node_id: "one",
    label: "ht-ridge",
    wanted: true,
    state: "published",
    status: { full_name: "ht-ridge.example.ts.net" },
  } as Publication;
  const names = [
    name,
    { ...name, state: "off" },
    { ...name, virtual_node_id: "other" },
  ] as Publication[];
  expect(phoneAddresses(listening(), names, "bunny.example")).toEqual([
    { host: "ht-ridge.example.ts.net", port: 4403 },
  ]);
});

it("offers the first port that no virtual node uses", () => {
  const at = (port: number) =>
    node({ settings: { name: "x", source_id: "radio", port } });
  expect(freePort([])).toBe(4403);
  expect(freePort([at(4403), at(4405)])).toBe(4404);
});

it("names the state without claiming more than was reported", () => {
  const label = (status: VirtualNode["status"]) => stateLabel(node({ status }));
  expect(label(undefined)).toBe("Off");
  expect(label({ state: "listening" })).toBe("Ready for apps");
  expect(label({ state: "listening", sessions: [session("a")] })).toBe(
    "1 app connected",
  );
  expect(label({ state: "unknown", sessions: [] })).toBe("Not confirmed");
});

it("explains every problem, including one that it does not know", () => {
  const text = (code: string | null) =>
    problemText(node({ status: { state: "failed", code } }));
  expect(text(null)).toBe("");
  expect(text("port_in_use")).toContain("port 4403");
  expect(text("port_not_published")).toContain("Choose that port");
  expect(text("something_new")).toContain("could not be opened");
});

it("names refused requests and every place that can connect", () => {
  expect(requestLabel("reboot_seconds")).toBe("Restart of the radio");
  expect(requestLabel("factory_reset_device")).toBe("Factory reset device");
  expect(reach(node(), [])).toHaveLength(1);
  const settings = { name: "x", source_id: "radio", lan: true, tailnet: true };
  expect(reach(node({ settings }), [])).toHaveLength(3);
  // A name opens again together with its connection.
  const name = { virtual_node_id: node().id, label: "ht-ridge", wanted: true };
  const places = (changes: object) =>
    reach(node(), [{ ...name, ...changes } as Publication]);
  expect(places({}).at(-1)).toContain("port 4403 of ht-ridge");
  // Nobody may think that there is no name, only because the request failed.
  expect(reach(node(), null).at(-1)).toContain("could not read");
  expect(reach(node({ id: "" }), null)).toHaveLength(1);
  expect(places({ wanted: false })).toHaveLength(1);
  expect(places({ virtual_node_id: "other" })).toHaveLength(1);
});

it("says in one line whether a connection works, and whether to look at it", () => {
  const line = (status: VirtualNode["status"], names: Publication[] = []) =>
    stateLine(node({ status }), names);
  expect(line({ state: "off" })).toBe("Off");
  expect(line({ state: "listening", radio_ready: true })).toBe(
    "Ready for apps",
  );
  expect(line({ state: "listening", radio_ready: false })).toBe(
    "Ready for apps. The radio is not connected.",
  );
  expect(line({ state: "failed", code: "port_in_use" })).toBe(
    "Cannot accept apps. Needs a look.",
  );
  const name = {
    virtual_node_id: "one",
    label: "ht-ridge",
    state: "expired",
  } as Publication;
  const ready = { state: "listening", radio_ready: true };
  expect(line(ready, [name])).toContain("Tailscale name needs a look");
  expect(line(ready, [{ ...name, state: "published" }])).toBe("Ready for apps");
  expect(line(ready, [{ ...name, virtual_node_id: "other" }])).toBe(
    "Ready for apps",
  );
});

it("gives exact values without an address that the person may not see", () => {
  const status = {
    state: "listening",
    addresses: ["192.0.2.10:4403"],
    radio_ready: false,
    sessions: [session("a"), { ...session("b"), ready: false }],
  };
  const item = node({ status });
  expect(nodeFacts(item, true)).toEqual(
    expect.arrayContaining([
      ["Open address", "192.0.2.10:4403"],
      ["Radio", "Not connected"],
      ["Settings changes from apps", "Refused"],
    ]),
  );
  expect(JSON.stringify(nodeFacts(item, false))).not.toContain("192.0.2");
  expect(nodeFacts(node(), true)[0]).toEqual(["Port", "4403, closed"]);
  // The gateway is never shown as the radio that an app reaches through it.
  const routed = node({
    status,
    settings: { ...item.settings, target_node_id: "!0a0b0c0d" },
  });
  const labels = nodeFacts(routed, true).map(([label]) => label);
  expect(labels).toContain("Gateway radio");
  expect(labels).not.toContain("Settings changes from apps");

  const [ready, loading] = appFacts(item, true);
  expect(ready?.[0]).toBe("App 1");
  expect(ready?.[1]).toContain("Connected since");
  expect(loading?.[1]).toContain("Loading the radio's data since");
  const seen = { ...session("a"), address: "192.0.2.21" };
  const shown = node({ status: { ...status, sessions: [seen] } });
  expect(appFacts(shown, true)[0]?.[0]).toBe("192.0.2.21");
  expect(appFacts(shown, false)[0]?.[0]).toBe("App 1");
});
