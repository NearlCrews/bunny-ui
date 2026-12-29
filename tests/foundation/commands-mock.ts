import type { Page, Route } from "@playwright/test";
import type {
  Command,
  CommandControl,
  CommandPauseInput,
  IdentityKeyView,
  NodeCommandCapabilities,
} from "../../contracts/foundation-client/types.gen";

/** Made-up answers for the pages of one radio that ask it for something or show its key. */

export const EPOCH = "12345678-1234-4234-8234-123456789abc";
export const NODE = "fixture-ridge";

export function options(): NodeCommandCapabilities {
  return {
    node_id: NODE,
    native_id: "!12345678",
    network_id: "fictional-network",
    protocol: "meshtastic",
    mqtt_only: false,
    identity_review_needed: false,
    reason: null,
    sources_truncated: false,
    epoch: EPOCH,
    sources: [
      {
        id: "fictional-radio",
        name: "Fictional command radio",
        physical_id: "!87654321",
        ready: true,
        reason: null,
        hop_limit: 3,
        channel_indices: [0, 1],
        channel_names: { "0": "Fictional", "1": "Workshop" },
      },
    ],
  };
}

export function recorded(state: Command["state"] = "outcome_unknown"): Command {
  return {
    request: {
      id: "fictional-command-1",
      operation: "traceroute",
      radio: {
        source_id: "fictional-radio",
        network_id: "fictional-network",
        protocol: "meshtastic",
        physical_id: "!87654321",
        generation: 2,
        configured_hop_limit: 3,
      },
      target: {
        network_id: "fictional-network",
        protocol: "meshtastic",
        native_id: "!12345678",
        mqtt_only: false,
      },
      created_at: "2026-12-24T12:00:00Z",
      expires_at: "2026-12-24T12:05:00Z",
    },
    state,
    changed_at: "2026-12-24T12:00:01Z",
    reason: null,
    evidence: [],
  };
}

/** Requests that a test controls. Nothing is sent. */
export async function mockCommands(
  page: Page,
  { paused = false, history = [] as Command[] } = {},
) {
  let control: CommandControl = { epoch: EPOCH, revision: 3, paused };
  await page.route("**/api/v1/commands/control", async (route) => {
    if (route.request().method() === "PUT")
      control = {
        ...(route.request().postDataJSON() as CommandPauseInput),
        revision: control.revision + 1,
      };
    await route.fulfill({ json: control });
  });
  await page.route("**/api/v1/nodes/*/commands/capabilities", (route) =>
    route.fulfill({ json: options() }),
  );
  await page.route(/\/api\/v1\/commands(?:\?.*)?$/, (route) =>
    route.fulfill({ json: { commands: history, next_after: null } }),
  );
}

/** A radio that shows two different keys. */
export async function mockKey(page: Page): Promise<void> {
  const key = (byte: number): string =>
    Buffer.alloc(32, byte).toString("base64");
  await page.route("**/api/v1/nodes/*/identity", (route) =>
    route.fulfill({
      json: {
        node_id: NODE,
        revision: 4,
        public_key: key(1),
        trust: "unverified_claim",
        conflict: true,
        conflicting_key: key(2),
        unverified_claim: false,
        updated_at: "2026-12-24T11:00:00Z",
      } satisfies IdentityKeyView,
    }),
  );
}

/** The pause of all sending, and each change of it that a page asked for. */
export class SendingPause {
  paused = true;
  revision = 3;
  readonly writes: CommandPauseInput[] = [];
  /** Answers the next change instead, for example with a failure. */
  next: ((route: Route) => Promise<void>) | null = null;

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/commands/control", async (route) => {
      if (route.request().method() === "PUT") {
        const body = route.request().postDataJSON() as CommandPauseInput;
        this.writes.push(body);
        const { next } = this;
        this.next = null;
        if (next) return next(route);
        this.paused = body.paused;
        this.revision += 1;
      }
      return route.fulfill({
        json: { epoch: EPOCH, revision: this.revision, paused: this.paused },
      });
    });
  }
}

/** Press the button of the notice, and confirm it. */
export async function turnOnSending(page: Page): Promise<void> {
  await page.locator("#main").getByRole("button", TURN_ON).click();
  await page.getByRole("dialog").getByRole("button", TURN_ON).click();
}
const TURN_ON = { name: "Turn on sending", exact: true } as const;
