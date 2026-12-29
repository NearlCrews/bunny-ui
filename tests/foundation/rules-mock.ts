import type { Page, Route } from "@playwright/test";
import type {
  Alert,
  Alerts,
  Attention,
  AttentionItem,
  AutomationSettings,
  RuleAttempt,
  RuleCheck,
  RuleDefinitionOutput,
  RuleDetail,
  RuleRun,
  RuleSummary,
} from "../../contracts/foundation-client/types.gen";

// A real rule that rules.spec.ts enables and timed-rules.spec.ts reads.
export const SCHEDULED = "Watch the fictional relay";
export const RULE = "00000000-0000-7000-8000-000000000001";
export const NETWORK = "fictional-network";
export const OTHER_NETWORK = "other-network";
const at = (minute: number): string =>
  `2026-12-24T12:${String(minute).padStart(2, "0")}:00Z`;

export const definition = (
  name = "Trace fictional ridge",
): RuleDefinitionOutput => ({
  version: 1,
  name,
  scope: { network_id: NETWORK, source_ids: [] },
  trigger: { kind: "interval", every_seconds: 1800 },
  conditions: { kind: "group", match: "all", items: [] },
  actions: [
    {
      kind: "request",
      operation: "traceroute",
      target: { select: "watched", node_ids: [], heard_within_seconds: 86_400 },
      channel_index: 0,
      hop_limit: null,
    },
  ],
  policy: {
    allow_mqtt_input: false,
    cooldown_scope: "rule",
    cooldown_seconds: 0,
    max_attempts: 1,
    max_responders: 1,
    max_runs: 0,
    max_runs_window_seconds: 86_400,
    max_targets: 1,
    priority: 5,
    retry_delay_seconds: 900,
  },
});

export const check: RuleCheck = {
  estimate: {
    sends: 48,
    daily_budget_ms: 432000,
    airtime_ms: 91_200,
    limited_by: "schedule",
  },
  issues: [],
  missing_permissions: [],
  permissions: ["radio:command"],
};

export const summary = (changes: Partial<RuleSummary> = {}): RuleSummary => ({
  id: RULE,
  name: "Trace fictional ridge",
  network_id: NETWORK,
  origin: "template",
  revision: 3,
  status: "disabled",
  transmits: true,
  trigger_kind: "interval",
  active_version: null,
  draft_changed: false,
  next_run_at: null,
  last_run: null,
  runs_in_window: 0,
  unmatched: 0,
  unmatched_at: null,
  unmatched_reason: null,
  updated_at: at(0),
  ...changes,
});

const attempt = (changes: Partial<RuleAttempt>): RuleAttempt => ({
  id: "attempt-1",
  position: 0,
  number: 1,
  kind: "request",
  decision: "send",
  reason: null,
  operation: "traceroute",
  airtime_ms: 1900,
  at: at(30),
  channel_index: 0,
  command_id: "fictional-command-7",
  next_at: null,
  outcome: "completed",
  outcome_reason: null,
  retry_at: null,
  source_id: "fictional-radio",
  source_name: "Fictional radio",
  target_id: "fixture-ridge",
  target_name: "Fixture Ridge",
  target_native_id: "!12345678",
  ...changes,
});

const run = (changes: Partial<RuleRun>): RuleRun => ({
  id: "run-1",
  rule_id: RULE,
  version: 1,
  trigger_kind: "interval",
  occurred_at: at(30),
  started_at: at(30),
  outcome: "acted",
  reason: null,
  repeated: 1,
  next_at: null,
  facts: {},
  attempts: [],
  ...changes,
});

export const runs: RuleRun[] = [
  run({ id: "run-3", attempts: [attempt({})] }),
  run({
    id: "run-2",
    started_at: at(20),
    outcome: "skipped",
    reason: "source_airtime_budget",
    attempts: [
      attempt({
        id: "attempt-2",
        decision: "skip",
        reason: "source_airtime_budget",
        command_id: null,
        outcome: null,
        airtime_ms: 0,
        next_at: at(50),
      }),
    ],
  }),
];
export const olderRuns: RuleRun[] = [
  run({ id: "run-1", started_at: at(10), outcome: "summary", repeated: 12 }),
];

export const item = (changes: Partial<AttentionItem> = {}): AttentionItem => ({
  id: "notice-1",
  kind: "notice",
  title: "Fixture Ridge is silent",
  severity: "warning",
  reason: null,
  can_acknowledge: true,
  count: 2,
  first_at: at(1),
  latest_at: at(5),
  node_id: "fixture-ridge",
  node_name: "Fixture Ridge",
  rule_id: RULE,
  rule_name: "Tell me about silence",
  source_id: null,
  source_name: null,
  ...changes,
});

const alert = (changes: Partial<Alert>): Alert => ({
  id: "alert-battery",
  name: "A battery runs low",
  detail: "Below 20%",
  network_name: null,
  revision: 1,
  status: "enabled",
  ...changes,
});

export const problem = (
  route: Route,
  status: number,
  code: string,
  detail: string,
): Promise<void> => route.fulfill({ status, json: { code, detail } });

/** A small rule service in the page's network layer. It holds one rule. */
export class RuleService {
  summary = summary();
  draft = definition();
  attention: AttentionItem[] = [];
  alerts: Alerts = {
    items: [
      alert({}),
      alert({
        id: "alert-quiet",
        name: "A radio goes quiet",
        detail: "No word for 6 hours",
      }),
      alert({
        id: "alert-connection",
        name: "Your radio disconnects",
        detail: "Fictional radio",
      }),
    ],
    messages: true,
    offer: false,
  };
  networks = [
    { id: NETWORK, name: "Fictional network", protocol: "meshtastic" },
  ];
  settings: AutomationSettings = {
    automation_paused: false,
    transmissions_paused: false,
    clock_paused_at: null,
    dropped_signals: 0,
    latest_seen_at: at(30),
    ticked_at: at(30),
    network_budget_ms: 36_000,
    source_budget_ms: 18_000,
    revision: 1,
    usage: [
      {
        kind: "network",
        id: NETWORK,
        used_ms: 5700,
        budget_ms: 36_000,
      },
    ],
  };
  check = check;
  recentRuns = runs;
  /** Every write, in order, with its idempotency key. */
  writes: Array<{ call: string; body: unknown; key: string | undefined }> = [];

  detail(): RuleDetail {
    return {
      summary: this.summary,
      draft: this.draft,
      active: this.summary.active_version ? this.draft : null,
      check: this.check,
    };
  }

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/networks", (route) =>
      route.fulfill({ json: this.networks }),
    );
    await page.route("**/api/v1/attention", (route) =>
      route.fulfill({ json: this.shown() }),
    );
    await page.route("**/api/v1/attention/*/acknowledge", (route) => {
      this.record(route, "acknowledge");
      this.attention = this.attention.slice(1);
      return route.fulfill({ json: this.shown() });
    });
    await page.route("**/api/v1/alerts", (route) => {
      if (route.request().method() === "POST") {
        this.record(route, "add alert");
        const added = alert({ id: "alert-own", name: "Added", detail: null });
        this.alerts = {
          ...this.alerts,
          items: [...this.alerts.items, added],
        };
      }
      return route.fulfill({ json: this.alerts });
    });
    await page.route("**/api/v1/alerts/offer", (route) => {
      this.record(route, "answer offer");
      const status = route.request().postDataJSON().accept
        ? "enabled"
        : "disabled";
      this.alerts = {
        ...this.alerts,
        items: this.alerts.items.map((item) => ({ ...item, status })),
        offer: false,
      };
      return route.fulfill({ json: this.alerts });
    });
    await page.route(
      /\/api\/v1\/rules\/alert-[a-z]+\/(enable|pause|resume)$/,
      (route) => {
        const [id, step] = route.request().url().split("/").slice(-2);
        this.record(route, step ?? "");
        this.alerts = {
          ...this.alerts,
          items: this.alerts.items.map((item) =>
            item.id === id
              ? {
                  ...item,
                  revision: item.revision + 1,
                  status: step === "pause" ? "paused" : "enabled",
                }
              : item,
          ),
        };
        return route.fulfill({ json: this.detail() });
      },
    );
    let deleted = false;
    await page.route(`**/api/v1/rules/${RULE}?revision=*`, (route) => {
      this.record(route, "delete");
      deleted = true;
      return route.fulfill({ status: 204 });
    });
    await page.route("**/api/v1/rules", (route) =>
      route.fulfill({ json: deleted ? [] : [this.summary] }),
    );
    await page.route("**/api/v1/rules/settings", (route) => {
      if (route.request().method() === "PUT") {
        this.record(route, "settings");
        const { accept_clock: _accepted, ...body } = route
          .request()
          .postDataJSON();
        this.settings = {
          ...this.settings,
          ...body,
          revision: this.settings.revision + 1,
        };
      }
      return route.fulfill({ json: this.settings });
    });
    await page.route("**/api/v1/rules/validate", (route) =>
      route.fulfill({ json: this.check }),
    );
    await page.route(`**/api/v1/rules/${RULE}/runs*`, (route) => {
      const query = new URL(route.request().url()).searchParams;
      const older = query.has("after");
      const outcome = query.get("outcome") ?? "all";
      const count = (kind: string) =>
        this.recentRuns.filter((run) => run.outcome === kind).length;
      return route.fulfill({
        json: {
          runs: (older ? olderRuns : this.recentRuns).filter(
            (run) => outcome === "all" || run.outcome === outcome,
          ),
          next_after: older || outcome !== "all" ? null : "run-2",
          acted_24h: count("acted"),
          skipped_24h: count("skipped"),
          counts_incomplete: false,
        },
      });
    });
    await page.route(`**/api/v1/rules/${RULE}/versions/1`, (route) =>
      route.fulfill({
        json: { version: 1, enabled_at: at(2), definition: this.draft },
      }),
    );
    await page.route(`**/api/v1/rules/${RULE}`, (route) => {
      if (route.request().method() === "PUT") {
        this.record(route, "save");
        this.draft = route.request().postDataJSON().definition;
        this.advance({ name: this.draft.name });
      }
      return route.fulfill({ json: this.detail() });
    });
    await page.route(
      new RegExp(`/api/v1/rules/${RULE}/(enable|disable|pause|resume)$`),
      (route) => {
        const change = route.request().url().split("/").at(-1) ?? "";
        this.record(route, change);
        const status = { disable: "disabled", pause: "paused" }[change];
        this.advance({
          status: (status ?? "enabled") as RuleSummary["status"],
          active_version: status === "disabled" ? null : 1,
          draft_changed: false,
        });
        return route.fulfill({ json: this.detail() });
      },
    );
  }

  private shown(): Attention {
    return {
      items: this.attention,
      total: this.attention.length,
      alerts_offer: this.alerts.offer,
    };
  }

  private advance(changes: Partial<RuleSummary>): void {
    this.summary = {
      ...this.summary,
      ...changes,
      revision: this.summary.revision + 1,
    };
  }

  private record(route: Route, call: string): void {
    const request = route.request();
    this.writes.push({
      call,
      body: request.postData() ? request.postDataJSON() : null,
      key: request.headers()["idempotency-key"],
    });
  }
}
