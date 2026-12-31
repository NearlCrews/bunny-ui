import { expect, type Page } from "@playwright/test";
import type {
  FleetRadio,
  OwnerManagement,
  OwnerOperation,
  SettingForm,
  SettingManagement,
  SettingPreview,
  SettingReading,
} from "../../contracts/foundation-client/types.gen";

/** The fictional radio whose settings the management tests read and change. */
export const radio: FleetRadio = {
  id: "meadow",
  name: "Meadow",
  protocol: "meshtastic",
  network_id: "field",
  native_id: "!00000102",
  last_heard_at: null,
  firmware_reports: [],
  sources: [
    {
      source_id: "cabin",
      source_name: "Cabin USB",
      transport: "serial",
      state: "connected",
      kind: "connection",
      reported_at: null,
    },
  ],
};
export const home = "/settings/radios/meadow";
export const source = "cabin";
export const service = "/api/v1/nodes/meadow/management";
export const readId = "6ddf1595-94ed-4bac-adb2-6aed38a719c3";
export const changeId = "91cdb408-ee0a-43df-8b2c-c83b0389ccf8";
export const untested =
  "BunnyUI has not tested this setting with this firmware and connection.";

type Setting = OwnerOperation["setting"];
type Value = SettingReading["value"];
interface FakeSetting {
  form: SettingForm;
  /** What a radio without a saved reading reports first. */
  reports: Value;
  text?: (value: Value) => string;
}
interface FakeOptions {
  available?: boolean;
  /** A reading that BunnyUI already saved. */
  saved?: Value;
  /** Why the saved value can only be read. */
  blocked?: string;
  /** The answer to a change never arrives, although the radio has it. */
  lost?: boolean;
  /** Requests stay in the queue. */
  queued?: boolean;
  /** A change waits for the restart of the radio. */
  restarts?: boolean;
}

/** Serve one setting of the fictional radio, with the words that the server would send. */
export async function fakeSetting(
  page: Page,
  setting: Setting,
  { form, reports, text = String }: FakeSetting,
  options: FakeOptions = {},
) {
  const { available = true, blocked = null } = options;
  const reading = (value: Value, revision: string): SettingReading => ({
    value,
    text: text(value),
    revision,
    read_at: new Date().toISOString(),
    blocked,
  });
  let saved =
    options.saved === undefined ? null : reading(options.saved, "saved");
  let previewRefusal: { status: number; code: string; detail: string } | null =
    null;
  const operations = new Map<string, OwnerOperation>();
  const submissions: { action: string; body: unknown; key: string }[] = [];
  const previews: unknown[] = [];
  let views = 0;
  const [read, change] =
    setting === "name"
      ? (["read", "rename"] as const)
      : ([`${setting}_read`, `${setting}_change`] as const);

  function receipt(
    changes: boolean,
    state: OwnerOperation["state"],
    result: SettingReading | null = null,
  ): OwnerOperation {
    return {
      id: changes ? changeId : readId,
      target_id: radio.id,
      source_id: source,
      setting,
      changes,
      action: changes ? change : read,
      state,
      code: null,
      explanation: null,
      reading: result,
      snapshot: null,
      created_at: new Date().toISOString(),
      expires_at: new Date(Date.now() + 180_000).toISOString(),
    };
  }

  /** End the last request with the value that the radio reports afterwards. */
  function finish(
    state: OwnerOperation["state"],
    value: Value,
    problem: { code: string; explanation: string } | null = null,
  ): void {
    const [key, operation] = [...operations].at(-1) ?? [];
    if (!key || !operation) throw new Error("Missing fictional request");
    saved = reading(value, `after-${operation.changes ? "change" : "read"}`);
    operations.set(key, { ...operation, state, ...problem, reading: saved });
  }

  await page.route("**/api/v1/fleet/meadow", (route) =>
    route.fulfill({ json: radio }),
  );
  await page.route("**/api/v1/nodes/meadow/management**", async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.slice(service.length);
    const connection = {
      target_id: radio.id,
      source_id: source,
      source_name: "Cabin USB",
      available,
      explanation: available ? null : untested,
      last_operation_id: [...operations.values()].at(-1)?.id ?? null,
    };
    if (!path) {
      views++;
      const overview: OwnerManagement = {
        ...connection,
        reason: available ? null : "owner_profile_unqualified",
        snapshot: null,
        settings: available
          ? [{ setting, text: saved?.text ?? "No saved read" }]
          : [],
      };
      return route.fulfill({ json: overview });
    }
    if (path.startsWith("/operations/by-key/")) {
      const found = operations.get(path.split("/").at(-1) ?? "");
      return found
        ? route.fulfill({ json: found })
        : route.fulfill({ status: 404, json: { code: "not_found" } });
    }
    const part = path.startsWith(`/settings/${setting}`)
      ? path.slice(`/settings/${setting}`.length)
      : null;
    if (part === "") {
      views++;
      const info: SettingManagement = { ...connection, form, reading: saved };
      return route.fulfill({ json: info });
    }
    if (part === "/previews") {
      const body = req.postDataJSON();
      previews.push(body);
      if (previewRefusal) {
        const { status, ...json } = previewRefusal;
        return route.fulfill({ status, json });
      }
      const before = saved?.value ?? "";
      const preview: SettingPreview = {
        source_id: source,
        target_id: radio.id,
        revision: saved?.revision ?? "",
        before,
        after: body.value,
        before_text: text(before),
        after_text: text(body.value),
      };
      return route.fulfill({ json: preview });
    }
    if (part === "/reads" || part === "/changes") {
      const changes = part === "/changes";
      const body = req.postDataJSON();
      const key = req.headers()["idempotency-key"] ?? "";
      expect(key).toMatch(/^[a-f\d-]{36}$/);
      submissions.push({ action: part.slice(1), body, key });
      operations.set(
        key,
        receipt(changes, changes && options.restarts ? "restarting" : "queued"),
      );
      if (!options.queued && !(changes && options.restarts))
        finish("verified", changes ? body.value : (saved?.value ?? reports));
      if (options.lost && changes) return route.abort("failed");
      return route.fulfill({ status: 202, json: receipt(changes, "queued") });
    }
    return route.abort();
  });
  return {
    submissions,
    operations,
    previews,
    receipt,
    finish,
    views: () => views,
    refusePreviews: (refusal: typeof previewRefusal) => {
      previewRefusal = refusal;
    },
  };
}
