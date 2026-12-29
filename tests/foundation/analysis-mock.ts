import type { Page, Route } from "@playwright/test";
import {
  exampleAvailability,
  exampleRun,
  exampleThread,
  unanswered,
} from "../../apps/web/src/features/analysis/fixtures";
import type {
  AvailabilityView,
  Payload,
  PreviewView,
  QuestionInput,
  RunView,
  SiteInput,
  ThreadSummary,
  Town,
  WeatherState,
} from "../../contracts/foundation-client/types.gen";
import { problem } from "./rules-mock";

export const THREAD = exampleThread.id;
export const [RIDGE, VALLEY] = exampleThread.aliases.map(
  (item) => item.name ?? "",
);
/** Another thread of the same person, which has an answer. */
export const OTHER_THREAD = "fictional-other-thread";
const PREVIEW = "fictional-preview";

const unreachable = (route: Route): Promise<void> =>
  problem(route, 503, "unavailable", "The service is not ready.");

/** A small question service in the page's network layer. It holds one thread. */
export class AnalysisService {
  availability: AvailabilityView = exampleAvailability;
  runs: RunView[] = [];
  /** The states that the next reads of a started run return. The last one stays. */
  states: RunView[] = [exampleRun];
  asked: QuestionInput[] = [];
  started: string[] = [];
  canceled: string[] = [];
  /** Answers of the start call that come before the first accepted one. */
  startFailures: Array<(route: Route) => Promise<void>> = [];
  /** The next reads of the availability and of a thread that fail. */
  availabilityFailures = 0;
  threadFailures = 0;
  /** The clock of the next reads of the availability. The last one stays. */
  clocks: string[] = [];
  /** Each read of the availability waits for this. */
  available: Promise<void> = Promise.resolve();
  /** An accepted start waits for this before it answers. */
  starting: Promise<void> = Promise.resolve();
  /** The person deleted the thread somewhere else. */
  deleted = false;
  runReads = 0;
  payloads: Payload[] = [];

  async install(page: Page): Promise<void> {
    await page.route("**/api/v1/analysis/**", (route) => this.answer(route));
  }

  private async answer(route: Route): Promise<void> {
    const request = route.request();
    const path = new URL(request.url()).pathname.replace(
      "/api/v1/analysis/",
      "",
    );
    const call = `${request.method()} ${path}`;
    const id = path.split("/")[1];
    if (call === "GET availability") {
      if (this.availabilityFailures-- > 0) return unreachable(route);
      await this.available;
      const now = this.clocks.length > 1 ? this.clocks.shift() : this.clocks[0];
      return route.fulfill({
        json: { ...this.availability, ...(now ? { now } : {}) },
      });
    }
    if (call === "POST preview") {
      this.asked.push(request.postDataJSON() as QuestionInput);
      return route.fulfill({ json: this.preview() });
    }
    if (call === "POST runs") {
      const fail = this.startFailures.shift();
      const { preview_id } = request.postDataJSON() as { preview_id: string };
      this.started.push(preview_id);
      if (fail) return fail(route);
      const run = { ...unanswered("queued"), ...this.identity() };
      this.runs = [...this.runs, run];
      await this.starting;
      return route.fulfill({ json: run });
    }
    if (call === `POST runs/${id}/cancel`) {
      this.canceled.push(id ?? "");
      this.states = [unanswered("canceled")];
      return route.fulfill({ json: this.advance() });
    }
    if (call === `GET runs/${id}`) {
      this.runReads += 1;
      return this.deleted
        ? problem(route, 404, "not_found", "This question does not exist.")
        : route.fulfill({ json: this.advance() });
    }
    if (call === `GET runs/${id}/payloads`)
      return route.fulfill({ json: this.payloads });
    const exists = this.runs.length > 0 && !this.deleted;
    if (call === "GET threads")
      return route.fulfill({
        json: [
          ...(exists ? [this.summary()] : []),
          {
            ...this.summary(),
            id: OTHER_THREAD,
            question: "An older question",
            state: "completed",
          },
        ],
      });
    if (call === `GET threads/${OTHER_THREAD}`)
      return route.fulfill({
        json: {
          ...exampleThread,
          id: OTHER_THREAD,
          runs: [{ ...exampleRun, thread_id: OTHER_THREAD }],
        },
      });
    if (call === `GET threads/${id}` && this.threadFailures-- > 0)
      return unreachable(route);
    if (call === `GET threads/${id}`)
      return exists
        ? route.fulfill({ json: { ...exampleThread, runs: this.runs } })
        : problem(route, 404, "not_found", "This thread does not exist.");
    return problem(route, 501, "not_mocked", call);
  }

  private identity(): Pick<RunView, "id" | "position" | "question"> {
    const position = this.runs.length + 1;
    return {
      id: `fictional-run-${position}`,
      position,
      question: this.asked.at(-1)?.question ?? "",
    };
  }

  /** A read moves the newest run to its next state. */
  private advance(): RunView | undefined {
    const last = this.runs.at(-1);
    const next = this.states.length > 1 ? this.states.shift() : this.states[0];
    if (!last || !next) return last;
    const { id, position, question } = last;
    const run = { ...next, id, position, question };
    this.runs = [...this.runs.slice(0, -1), run];
    return run;
  }

  private summary(): ThreadSummary {
    const last = this.runs.at(-1) ?? exampleRun;
    return {
      id: THREAD,
      question: this.runs[0]?.question ?? "",
      runs: this.runs.length,
      state: last.state,
      created_at: exampleThread.created_at,
      updated_at: exampleThread.updated_at,
      expires_at: exampleThread.expires_at,
    };
  }

  private preview(): PreviewView {
    return {
      run_id: PREVIEW,
      thread_id: THREAD,
      question: this.asked.at(-1)?.question ?? "",
      asked: "Could weather help explain this link change?",
      removed: 1,
      model: exampleRun.model,
      model_name: exampleRun.model_name,
      provider: "OpenRouter",
      blocked: this.availability.blocked,
      request_ceiling: 24_000,
      run_limit: 1_000_000,
      expires_at: exampleThread.created_at,
      scope: exampleRun.scope,
      aliases: exampleThread.aliases,
      payload: {
        number: 1,
        text: JSON.stringify({ question: "Fictional", facts: [] }),
        bytes: 37,
        state: "ready",
        code: null,
        sent_at: null,
      },
    };
  }
}

/** Two towns with one name, as a lookup returns them. */
export const TOWNS: [Town, Town] = [
  {
    name: "Berlin",
    region: "State of Berlin",
    country: "Germany",
    place: { latitude: 52.5, longitude: 13.4 },
  },
  {
    name: "Berlin",
    region: "New Hampshire",
    country: "United States",
    place: { latitude: 44.5, longitude: -71.2 },
  },
];

/** The places for the weather, and a lookup of towns that contacts nobody. */
export class WeatherPlaces {
  added: SiteInput[] = [];
  settings = { revision: 0, enabled: false };
  /** What each lookup sent, with its address. */
  lookups: { url: string; words: string }[] = [];
  /** Answers of the next lookups. After them, every lookup finds both towns. */
  answers: Array<(route: Route) => Promise<void>> = [];

  async install(page: Page): Promise<void> {
    await page.route(/\/api\/v1\/weather(\/|$)/, (route) => this.answer(route));
  }

  private async answer(route: Route): Promise<void> {
    const request = route.request();
    const call = `${request.method()} ${new URL(request.url()).pathname.replace("/api/v1/weather", "")}`;
    if (call === "POST /town-searches") {
      const { words } = request.postDataJSON() as { words: string };
      this.lookups.push({ url: request.url(), words });
      const next = this.answers.shift();
      return next ? next(route) : route.fulfill({ json: { towns: TOWNS } });
    }
    if (call === "POST /sites")
      this.added.push(request.postDataJSON() as SiteInput);
    else if (call === "PUT /settings") {
      const { enabled } = request.postDataJSON() as { enabled: boolean };
      this.settings = { revision: this.settings.revision + 1, enabled };
    } else if (call !== "GET ") return problem(route, 501, "not_mocked", call);
    return route.fulfill({ json: this.state() });
  }

  private state(): WeatherState {
    return {
      settings: this.settings,
      fixture_mode: false,
      paused: null,
      sites: this.added.map(({ name, latitude, longitude }, index) => ({
        site: {
          id: `fictional-site-${index}`,
          name,
          place: { latitude, longitude },
          revision: 1,
          created_at: "2026-12-01T00:00:00Z",
        },
      })),
    };
  }
}
