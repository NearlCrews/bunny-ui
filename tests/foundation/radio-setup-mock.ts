import type { Page } from "@playwright/test";
import type {
  DirectSource,
  FoundRadio,
  MqttSource,
  Network,
  RadioCheck,
} from "../../contracts/foundation-client/types.gen";

/** A made-up server for the steps that add a connection. No radio is involved. */

export const CHECK = "check-made-up";
export const SOURCE = "source-made-up";
const STAMP = "2026-12-24T12:00:00Z";

export function foundRadio(
  name: string,
  extra: Partial<FoundRadio> = {},
): FoundRadio {
  return {
    transport: "serial",
    endpoint: `/dev/serial/by-id/usb-${name.replaceAll(" ", "_")}`,
    name,
    port: 4403,
    serial_ending: "4C1F",
    ...extra,
  };
}

export const usbAddress = {
  transport: "serial",
  endpoint: "/dev/serial/by-id/usb-Heltec_V3",
  port: 4403,
  baudrate: 115_200,
} as const;
export const bluetoothAddress = {
  ...usbAddress,
  transport: "ble",
  endpoint: "AA:BB:CC:00:11:22",
} as const;

export function radioCheck(
  state: string,
  extra: Partial<RadioCheck> = {},
): RadioCheck {
  return {
    id: CHECK,
    state,
    address: usbAddress,
    created_at: STAMP,
    expires_at: "2026-12-24T12:15:00Z",
    ...extra,
  };
}

export const known = {
  name: "Harbor Light",
  node_id: "!a1b2c3d4",
  firmware: "2.8.1",
};

const network = (id: string, name: string): Network =>
  ({ id, name, protocol: "meshtastic" }) as Network;

const directSource = (state: string, code?: string): DirectSource =>
  ({
    id: SOURCE,
    revision: 1,
    settings: {
      name: known.name,
      enabled: state !== "disabled",
      transport: "serial",
      endpoint: usbAddress.endpoint,
      network_id: "home",
    },
    health: { state, code },
  }) as DirectSource;

const mqttSource = (
  state: string,
  { topics, hostname }: SetupServer,
): MqttSource =>
  ({
    id: SOURCE,
    revision: 3,
    client_id: "made-up",
    credentials_set: false,
    settings: {
      name: "Mesh in Europe",
      enabled: true,
      hostname,
      port: 1883,
      tls: false,
      topics,
      network_id: "home",
    },
    health: { state },
  }) as MqttSource;

export interface SetupServer {
  search: { state: string; radios: FoundRadio[] };
  check: RadioCheck | null;
  /** The state of the saved connection. Null means that none is saved. */
  direct: string | null;
  /** Why the saved radio does not connect. */
  directCode?: string;
  mqtt: string | null;
  topics: string[];
  /** The MQTT server. Any other than the public one has its answers in its settings. */
  hostname: string;
  networks: Network[];
  /** The server is away. */
  down: boolean;
  /** Answers to a search, and to each request that begins something, wait for this. */
  hold: Promise<void> | null;
  /** Answers from the home network wait for this. */
  holdNetwork: Promise<void> | null;
  /** The end of a path. The server does the next such request, but its answer is lost. */
  lose: string | null;
  /** Each request that changes something, with its body. */
  writes: { path: string; method: string; body: unknown; key?: string }[];
}

export const HOME = network("home", "Home");
export const CABIN = network("cabin", "Cabin");

export async function serveSetup(
  page: Page,
  start: Partial<SetupServer> = {},
): Promise<SetupServer> {
  const server: SetupServer = {
    search: { state: "ready", radios: [] },
    check: null,
    direct: null,
    mqtt: null,
    topics: ["msh/EU_868/2/e/LongFast/#"],
    hostname: "mqtt.meshtastic.org",
    networks: [HOME],
    down: false,
    hold: null,
    holdNetwork: null,
    lose: null,
    writes: [],
    ...start,
  };
  const lists: Record<string, () => unknown> = {
    "direct/sources": () =>
      server.direct ? [directSource(server.direct, server.directCode)] : [],
    "mqtt/sources": () =>
      server.mqtt ? [mqttSource(server.mqtt, server)] : [],
    "meshcore/sources": () => [],
    networks: () => server.networks,
  };
  for (const [path, answer] of Object.entries(lists))
    await page.route(`**/api/v1/${path}`, (route) =>
      server.down ? route.abort("failed") : route.fulfill({ json: answer() }),
    );
  await page.route("**/api/v1/radio-setup/**", async (route) => {
    const request = route.request();
    if (server.down) return route.abort("failed");
    const path =
      new URL(request.url()).pathname.split("/radio-setup/")[1] ?? "";
    const method = request.method();
    const body = request.postDataJSON() as Record<string, unknown> | null;
    if (method !== "GET" && path !== "searches")
      server.writes.push({
        path,
        method,
        body,
        key: request.headers()["idempotency-key"],
      });
    if (["searches", "checks", "internet"].includes(path)) await server.hold;
    const answer = (json: unknown, status = 200): Promise<void> => {
      if (!server.lose || method === "GET" || !path.endsWith(server.lose))
        return route.fulfill({ status, json });
      server.lose = null;
      return route.abort("failed");
    };
    if (path === "searches" && body?.transport === "tcp")
      await server.holdNetwork;
    if (path === "searches")
      return answer({
        transport: body?.transport,
        state: server.search.state,
        // A radio on a cable never answers on the network, and the other way around.
        radios: server.search.radios.filter(
          ({ transport }) =>
            (body?.transport === "tcp") === (transport === "tcp"),
        ),
      });
    const connection = {
      source_id: SOURCE,
      revision: 1,
      network_id: "home",
    };
    if (path === "internet") {
      server.mqtt ??= "connecting";
      return answer(connection, 201);
    }
    if (path === "checks") server.check = radioCheck("reading");
    else if (path.endsWith("/connection")) {
      server.check = radioCheck("connected", { ...known, source_id: SOURCE });
      server.direct ??= "connecting";
      return answer(connection);
    } else if (path.endsWith("/code"))
      server.check = radioCheck("pairing", { address: bluetoothAddress });
    else if (method === "DELETE") server.check = radioCheck("canceled");
    return server.check
      ? answer(server.check, path === "checks" ? 201 : 200)
      : answer({ code: "radio_check_not_found", detail: "Not found." }, 404);
  });
  return server;
}
