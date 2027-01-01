import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import type { MessageSearchHit } from "../../shared/messages-search-api";
import {
  dateRangeBounds,
  highlightSegments,
  hitConversationTitle,
  searchErrorMessage,
  splitSearchTerms,
  unsearchableSummary,
} from "./search";

describe("message search helpers", () => {
  it("highlights multi-term queries safely without HTML injection", () => {
    const terms = splitSearchTerms("  bridge   <script>   BRIDGE ");
    expect(terms).toEqual(["bridge", "<script>"]);

    const text = "Check <script>alert(1)</script> at Maple Creek Bridge today.";
    const parts = highlightSegments(text, terms);
    expect(parts).toEqual([
      { text: "Check ", hit: false },
      { text: "<script>", hit: true },
      { text: "alert(1)</script> at Maple Creek ", hit: false },
      { text: "Bridge", hit: true },
      { text: " today.", hit: false },
    ]);
    expect(parts.map((part) => part.text).join("")).toBe(text);
  });

  it("treats %, _, and \\ as literal characters", () => {
    const text = "Battery 80% on node_2 path C:\\mesh";
    const parts = highlightSegments(text, ["80%", "node_2", "C:\\mesh"]);
    expect(parts.filter((part) => part.hit).map((part) => part.text)).toEqual([
      "80%",
      "node_2",
      "C:\\mesh",
    ]);
  });

  it("starts Today at local midnight and computes 7-day and 30-day UTC bounds", () => {
    const now = new Date(2026, 11, 31, 15, 20, 0, 0);
    const localMidnight = new Date(2026, 11, 31, 0, 0, 0, 0);
    const today = dateRangeBounds("1d", now);
    expect(today).toEqual({
      since: localMidnight.toISOString(),
      until: now.toISOString(),
    });
    expect(Date.parse(today.until) - Date.parse(today.since)).toBe(
      (15 * 60 + 20) * 60_000,
    );

    const utcNow = new Date("2026-12-31T15:20:00.000Z");
    expect(dateRangeBounds("7d", utcNow)).toEqual({
      since: "2026-12-24T15:20:00.000Z",
      until: "2026-12-31T15:20:00.000Z",
    });
    expect(dateRangeBounds("30d", utcNow)).toEqual({
      since: "2026-12-01T15:20:00.000Z",
      until: "2026-12-31T15:20:00.000Z",
    });
  });

  it("formats unsearchable channel disclosures, hit titles, and search errors", () => {
    expect(unsearchableSummary([], false, 0)).toBe("");
    expect(unsearchableSummary(["Beacon Test"], false, 0)).toBe(
      "Not searched: Beacon Test does not save message text.",
    );
    expect(unsearchableSummary(["Beacon Test"], false, 4)).toBe(
      "Not searched: Beacon Test does not save message text, and 4 messages have no saved text.",
    );
    expect(unsearchableSummary(["Alpha", "Beta"], true, 1000)).toBe(
      "Not searched: Alpha, Beta, and other channels do not save message text, and 1,000+ messages have no saved text.",
    );
    expect(unsearchableSummary([], false, 1)).toBe(
      "Not searched: 1 message has no saved text.",
    );

    const channelHit = {
      conversation_id: "c1",
      conversation_kind: "channel",
      conversation_channel: "LongFast",
      conversation_everyone: true,
      conversation_nodes: [],
    } as unknown as MessageSearchHit;
    expect(hitConversationTitle(channelHit)).toBe("LongFast (primary channel)");

    const directHit = {
      conversation_id: "d1",
      conversation_kind: "direct",
      conversation_channel: null,
      conversation_everyone: false,
      conversation_nodes: [
        { id: "own", native_id: "!1", name: "Harbor Light", own: true },
        { id: "peer", native_id: "!2", name: "Cedar Ridge", own: false },
      ],
    } as unknown as MessageSearchHit;
    expect(hitConversationTitle(directHit)).toBe("Cedar Ridge");

    expect(
      searchErrorMessage(new ApiError(503, "search_timed_out", "timeout")),
    ).toContain("Search took too long.");
    expect(
      searchErrorMessage(new ApiError(422, "invalid_search_query", "bad")),
    ).toContain("Use up to 8 words.");
  });
});
