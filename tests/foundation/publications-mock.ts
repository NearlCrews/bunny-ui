import type { Page, Route } from "@playwright/test";
import type {
  AccessKey,
  DirectSource,
  Publication,
  VirtualNode,
} from "../../contracts/foundation-client/types.gen";

/** A made-up connection for the phone app, with its Tailscale names and token. */

export const at = "2026-12-25T12:00:00Z";
const radio: DirectSource = {
  id: "fictional-gateway",
  revision: 1,
  settings: {
    name: "Fictional gateway",
    network_id: "fictional-network",
    expected_node_id: "!1234abcd",
    transport: "tcp",
    endpoint: "gateway.example.invalid",
    enabled: true,
  },
};
export const node: VirtualNode = {
  id: "fictional-endpoint",
  revision: 3,
  administration_until: null,
  settings: {
    name: "Fictional endpoint",
    source_id: radio.id,
    port: 4403,
    target_node_id: null,
    enabled: true,
    lan: false,
    tailnet: false,
    max_sessions: 8,
    can_send: true,
  },
  status: {
    state: "listening",
    addresses: ["127.0.0.1:4403"],
    radio_ready: true,
    snapshot_at: at,
    sessions: [],
    refusals: [],
  },
};
export const published = (changes: Partial<Publication> = {}): Publication => {
  const label = changes.label ?? "ht-ridge";
  return {
    id: "first",
    revision: 1,
    virtual_node_id: node.id,
    label,
    wanted: true,
    binding: { source_id: radio.id, radio_node_id: "!1234abcd" },
    replaces_id: null,
    retiring_since: null,
    device_id: "nFictional",
    last_app_at: at,
    binding_changed: false,
    state: "published",
    status: {
      tailnet: "connected",
      full_name: `${label}.fictional.ts.net`,
      port_open: true,
      sessions: 1,
      observed_at: at,
    },
    ...changes,
  };
};
const starting = {
  state: "starting",
  device_id: null,
  last_app_at: null,
  status: {},
};
export const valid: AccessKey = {
  stored: true,
  revision: 1,
  state: "valid",
  expires_at: "2099-03-25T12:00:00Z",
  checked_at: at,
};

/** Answers like the service, so that each test controls the state that it shows. */
export class PublicationMock {
  readonly requests: { method: string; url: string; body: unknown }[] = [];
  refuse: { status: number; code: string; detail: string } | null = null;
  constructor(
    public names: Publication[] = [],
    public token: AccessKey = valid,
    public nodes: VirtualNode[] = [node],
  ) {}

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/direct/sources", (route) =>
      route.request().method() === "GET"
        ? route.fulfill({ json: [radio] })
        : route.abort(),
    );
    await page.route("**/api/v1/virtual-nodes", (route) =>
      route.fulfill({ json: this.nodes }),
    );
    await page.route(/\/api\/v1\/publications/, (route) => this.answer(route));
    await page.route(/\/api\/v1\/integrations\/tailscale/, (route) =>
      this.answer(route, true),
    );
  }

  private async answer(route: Route, token = false): Promise<void> {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    if (method === "GET")
      return route.fulfill({ json: token ? this.token : this.names });
    const body = request.postDataJSON() as Record<string, unknown> | null;
    this.requests.push({
      method,
      url: url.pathname.replace("/api/v1", "") + url.search,
      body,
    });
    if (this.refuse) {
      const { status, ...problem } = this.refuse;
      return route.fulfill({ status, json: { status, ...problem } });
    }
    if (token) {
      const revision = (this.token.revision ?? 0) + 1;
      this.token =
        method === "PUT"
          ? { stored: true, revision, state: "unchecked" }
          : { stored: false, revision, state: "missing" };
      return route.fulfill({ json: this.token });
    }
    if (method === "POST") {
      const added = published({
        id: "second",
        label: (body?.label as string | undefined) ?? "bunnyui",
        web_account: body?.web_account as string | undefined,
        replaces_id: body?.replaces_id as string | null,
        ...starting,
      });
      this.names = [...this.names, added];
      return route.fulfill({ status: 201, json: added });
    }
    const id = url.pathname.split("/").at(-1);
    const change = (item: Publication): Publication =>
      item.id !== id
        ? item
        : method === "DELETE"
          ? { ...item, state: "retiring", retiring_since: at }
          : {
              ...item,
              revision: item.revision + 1,
              wanted: body?.wanted === true,
              binding_changed: false,
              state: body?.wanted ? "published" : "off",
            };
    this.names = this.names.map(change);
    return method === "DELETE"
      ? route.fulfill({ status: 204 })
      : route.fulfill({ json: this.names.find((item) => item.id === id) });
  }
}
