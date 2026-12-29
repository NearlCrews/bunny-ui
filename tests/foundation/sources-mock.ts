import { expect, type Locator, type Page, type Route } from "@playwright/test";
import type {
  Channel,
  DirectSource,
  Identity,
  MeshCoreSource,
  MqttSource,
  Network,
} from "../../contracts/foundation-client/types.gen";

export const HOME = "/sources/settings";
export const MESH: Network = {
  id: "fictional-mesh",
  name: "Fictional mesh",
  protocol: "meshtastic",
};
export const CORE_MESH: Network = {
  id: "fictional-core-mesh",
  name: "Fictional MeshCore mesh",
  protocol: "meshcore",
};
export const PUBLIC_KEY = "a1".repeat(32);

export const radio = (
  settings: Partial<DirectSource["settings"]> = {},
  health: DirectSource["health"] = { state: "connected" },
): DirectSource => ({
  id: "fictional-radio",
  revision: 3,
  settings: {
    name: "Fictional radio",
    network_id: MESH.id,
    transport: "tcp",
    endpoint: "radio.example.invalid",
    port: 4403,
    baudrate: 115200,
    expected_node_id: "!1234abcd",
    enabled: false,
    ingress_per_second: 100,
    operation_timeout_seconds: 15,
    handshake_timeout_seconds: 90,
    ...settings,
  },
  health,
});

export const companion = (
  settings: Partial<MeshCoreSource["settings"]> = {},
  health: MeshCoreSource["health"] = { state: "connected" },
): MeshCoreSource => ({
  id: "fictional-companion",
  revision: 3,
  settings: {
    name: "Fictional companion",
    network_id: CORE_MESH.id,
    source_type: "companion",
    transport: "tcp",
    endpoint: "companion.example.invalid",
    port: 5000,
    expected_public_key: PUBLIC_KEY,
    enabled: false,
    ...settings,
  },
  capabilities: ["observe", "traffic", "signal", "contacts"],
  health,
});

export const server = (
  settings: Partial<MqttSource["settings"]> = {},
): MqttSource => ({
  id: "fictional-server",
  revision: 2,
  client_id: "bunny-ui-fictional-server",
  credentials_set: true,
  settings: {
    name: "Fictional server",
    network_id: MESH.id,
    hostname: "mqtt.example.invalid",
    port: 8883,
    topics: ["msh/US/2/e/#"],
    tls: true,
    allow_insecure: false,
    enabled: false,
    ingress_per_second: 100,
    ...settings,
  },
  health: { state: "subscribed" },
});

export interface Write {
  method: string;
  path: string;
  key: string;
  body: Record<string, unknown>;
}

const LISTS = {
  "/direct/sources": "direct",
  "/meshcore/sources": "meshcore",
  "/mqtt/sources": "servers",
} as const;
type Stored = { id: string; revision: number; settings: object };

/** The connections of a server in the page's network layer. */
export class SourceService {
  networks: Network[] = [MESH, CORE_MESH];
  direct: DirectSource[] = [];
  meshcore: MeshCoreSource[] = [];
  servers: MqttSource[] = [];
  channels: Channel[] = [];
  /** Every protected read, and every change, in order. */
  reads: string[] = [];
  writes: Write[] = [];
  /** Answers a request in another way. It returns true when it did. */
  onread: (route: Route, path: string) => Promise<boolean> = async () => false;
  onwrite: (route: Route, write: Write) => Promise<boolean> = async () => false;

  async install(page: Page): Promise<void> {
    await page.route(
      /\/api\/v1\/(networks|(direct|meshcore|mqtt)\/(sources|checks))(\/|$)/,
      (route) => this.#answer(route),
    );
  }

  async #answer(route: Route): Promise<void> {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace("/api/v1", "");
    if (request.method() === "GET") {
      this.reads.push(path);
      if (await this.onread(route, path)) return;
      await route.fulfill({
        json: path.endsWith("/channels")
          ? this.channels
          : path === "/networks"
            ? this.networks
            : this[LISTS[path as keyof typeof LISTS]],
      });
      return;
    }
    const write: Write = {
      method: request.method(),
      path,
      key: request.headers()["idempotency-key"] ?? "",
      body: request.postDataJSON(),
    };
    this.writes.push(write);
    if (await this.onwrite(route, write)) return;
    await route.fulfill(this.#store(write));
  }

  #store({ path, body }: Write): { status: number; json: object } {
    if (path === "/networks") {
      const network = { id: "made-mesh", ...body } as unknown as Network;
      this.networks = [...this.networks, network];
      return { status: 201, json: network };
    }
    const [root, id] =
      path.match(/^(\/\w+\/sources)(?:\/(.+))?$/)?.slice(1) ?? [];
    const list = this[LISTS[root as keyof typeof LISTS]] as unknown as Stored[];
    const { credentials, revision: _, ...settings } = body;
    let stored = list.find((item) => item.id === id);
    if (!stored) {
      stored = { id: "made-connection", revision: 0, settings };
      list.push(stored);
    }
    Object.assign(stored, {
      revision: stored.revision + 1,
      settings,
      ...(credentials ? { credentials_set: true } : {}),
    });
    return {
      status: 202,
      json: { id: stored.id, revision: stored.revision, work_id: "work-1" },
    };
  }
}

/** Decide which permissions the account has at each check. */
export async function mockPermissions(
  page: Page,
  permissions: (granted: string[]) => string[],
): Promise<{ checks: () => number; answered: () => number }> {
  let checks = 0;
  let answered = 0;
  await page.route("**/api/v1/auth/me", async (route) => {
    checks += 1;
    const response = await route.fetch();
    const identity = (await response.json()) as Identity;
    await route.fulfill({
      response,
      json: { ...identity, permissions: permissions(identity.permissions) },
    });
    answered += 1;
  });
  return { checks: () => checks, answered: () => answered };
}

export const field = (page: Page, name: string): Locator =>
  page.locator("#main").getByLabel(name, { exact: true });
export const button = (page: Page, name: string): Locator =>
  page.locator("#main").getByRole("button", { name, exact: true });
export const heading = (page: Page): Locator => page.locator("#page-heading");
/** What went wrong, for the whole page. */
export const alert = (page: Page): Locator =>
  page.locator("#main").getByRole("alert").filter({ hasText: /\S/ });
export const readOnly = (page: Page): Locator =>
  page.getByText("Only an administrator can see and change the settings", {
    exact: true,
  });
export const freeRadio = (page: Page): Locator =>
  page.getByRole("dialog", { name: "Is the radio free?" });

/** Open the page of a connection, and optionally its form. */
export async function openSource(
  page: Page,
  { id, settings }: { id: string; settings: { name: string } },
  edit = false,
): Promise<void> {
  await page.goto(`${HOME}/${id}`);
  await expect(heading(page)).toHaveText(settings.name);
  if (!edit) return;
  await button(page, "Change settings").click();
  await expect(heading(page)).toHaveText("Change settings");
  await expect(heading(page)).toBeFocused();
}
