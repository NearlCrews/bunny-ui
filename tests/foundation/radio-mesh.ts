import { expect, type Page } from "@playwright/test";
import type {
  Workspace,
  WorkspaceNode,
} from "../../contracts/foundation-client/types.gen";
import {
  backLink,
  clearCenter,
  controlEvents,
  emitEvent,
} from "./workspace-controls";
import { makeNode, makeSnapshot, makeWorkspace } from "./workspace-data";

/** A small made-up mesh that a test can change, for tests of the map. */

/** The time that every made-up result was read. */
export const NOW = Date.parse("2026-12-24T12:00:00Z");

export const minutesAgo = (minutes: number): string =>
  new Date(NOW - minutes * 60_000).toISOString();

export function radio(
  id: string,
  name: string,
  place: [longitude: number, latitude: number] | null,
  extra: Partial<WorkspaceNode> = {},
): WorkspaceNode {
  return makeNode(1, {
    id,
    name,
    protocol: "meshtastic",
    last_heard: minutesAgo(5),
    heard_via: "direct",
    heard_snr_db: 4,
    position: place && {
      longitude: place[0],
      latitude: place[1],
      origin: "reported",
      observed_at: minutesAgo(5),
      freshness: "fresh",
      precision_m: null,
    },
    ...extra,
  });
}

export interface Answer {
  data: Workspace;
  source: string;
  ruleSentAt?: string;
}

/** Answer each read with the same made-up mesh, which a test can change. The source
    "none" means that nothing is connected yet. */
export async function serve(
  page: Page,
  overrides: Partial<Workspace>,
  source = "connected",
): Promise<Answer> {
  const sources = (state: string): Workspace["sources"] =>
    state === "none"
      ? []
      : [
          {
            id: "src-1",
            name: "Attic",
            protocol: "meshtastic",
            state,
            capabilities: ["observe"],
            connection: "serial",
          },
        ];
  await controlEvents(page);
  const answer: Answer = {
    data: makeWorkspace({ links: [], traffic: [], ...overrides }),
    source,
  };
  const read = (): Workspace => {
    const present = sources(answer.source);
    const { options } = answer.data;
    return {
      ...answer.data,
      sources: present,
      options: present.length ? options : { ...options, sources: [] },
    };
  };
  await page.route("**/api/v1/snapshot", (route) =>
    route.fulfill({
      json: {
        ...makeSnapshot(sources(answer.source)),
        cursor: answer.data.cursor,
        nodes: answer.data.nodes.map(({ id, name }) => ({ id, name })),
        rule_sent_at: answer.ruleSentAt ?? null,
      },
    }),
  );
  await page.route("**/api/v1/workspace?**", (route) =>
    route.fulfill({
      json: read(),
    }),
  );
  await page.route("**/api/v1/workspace", (route) =>
    route.fulfill({
      json: read(),
    }),
  );
  return answer;
}

/** Let the mesh change, and tell the page that something new arrived. */
export async function change(
  page: Page,
  answer: Answer,
  next: { data?: Partial<Workspace>; source?: string },
): Promise<void> {
  answer.data = {
    ...answer.data,
    ...next.data,
    cursor: `${answer.data.cursor}1`,
  };
  answer.source = next.source ?? answer.source;
  await emitEvent(page);
}

export async function openMap(page: Page): Promise<void> {
  await page.goto("/map");
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
}

export const own = radio("own", "Attic", [-83, 42], {
  own_source_id: "src-1",
  heard_via: null,
  heard_snr_db: null,
});

/** One radio alone stands in the middle of the clear part of the map. */
export async function serveOne(page: Page): Promise<void> {
  await serve(page, { nodes: [radio("barn", "Barn", [-83, 42])] });
}

/** Press the map in the middle of its clear part. */
export async function pressCenter(page: Page): Promise<void> {
  await expect(page.getByTestId("renderer-surface")).toHaveAttribute(
    "data-ready",
    "true",
  );
  await page
    .locator(".renderer-canvas")
    .click({ position: await clearCenter(page) });
}

/** The question before a press on the map discards what was not saved. */
export const leaving = (page: Page) =>
  page.getByRole("dialog", { name: "Leave this page?" });

/** Goes back, and gives up what was typed. */
export async function leaveWithDraft(page: Page): Promise<void> {
  await backLink(page).click();
  await leaving(page).getByRole("button", { name: "Leave page" }).click();
}
