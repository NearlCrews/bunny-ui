import { describe, expect, it } from "vitest";
import { ApiError } from "../../shared/api";
import {
  beginAttempt,
  dismissReview,
  type ReviewDraft,
  type ReviewedWrite,
  viewBlock,
} from "./review-actions";

const reply = (status: number): ApiError =>
  new ApiError(status, "fictional_reply", "Fictional reply.");
const lost = new TypeError("Fictional lost response");

/** Send the reviewed write once, and report whether the failure settles it. */
function attempt(review: ReviewedWrite, failure: unknown): boolean {
  return beginAttempt(review)(failure);
}

describe("reviewed write attempts", () => {
  it("marks the write as sent and uncertain before a response arrives", () => {
    const review: ReviewedWrite = { attempted: false };
    beginAttempt(review);
    expect(review).toEqual({ attempted: true, uncertain: true });
  });

  it.each([400, 403, 404, 409, 422])(
    "settles a first attempt that the service rejects with %i",
    (status) => {
      expect(attempt({ attempted: false }, reply(status))).toBe(true);
    },
  );

  it.each([
    ["a lost response", lost],
    ["a server failure", reply(500)],
    ["an unavailable service", reply(503)],
  ])("keeps the reviewed write after %s", (_name, failure) => {
    const review: ReviewedWrite = { attempted: false };
    expect(attempt(review, failure)).toBe(false);
    expect(review).toEqual({ attempted: true, uncertain: true });
  });

  it("does not let a denied retry settle an original with a lost response", () => {
    const review: ReviewedWrite = { attempted: false };
    expect(attempt(review, lost)).toBe(false);
    expect(attempt(review, reply(403))).toBe(false);
    expect(review).toEqual({ attempted: true, uncertain: true });
  });

  it("keeps the write for reauthentication without inventing uncertainty", () => {
    const review: ReviewedWrite = { attempted: false };
    expect(attempt(review, reply(401))).toBe(false);
    expect(review).toEqual({ attempted: true, uncertain: false });
    // No attempt could have been recorded, so a later denial is definite.
    expect(attempt(review, reply(403))).toBe(true);
  });

  it("preserves the original uncertainty through repeated authorization failures", () => {
    const review: ReviewedWrite = { attempted: false };
    attempt(review, lost);
    for (const status of [401, 403, 401, 403]) {
      expect(attempt(review, reply(status))).toBe(false);
      expect(review.uncertain).toBe(true);
    }
    // A conflict is decided after the recorded request lookup.
    expect(attempt(review, reply(409))).toBe(true);
  });
});

describe("dismissed reviews", () => {
  /** Send one write for each failure, then dismiss its open review. */
  function dismissAfter(failures: unknown[]) {
    const review: ReviewedWrite = { attempted: false };
    const draft: ReviewDraft = { review, reviewOpen: true };
    for (const failure of failures) attempt(review, failure);
    const focus = dismissReview(draft, "fictional-opener");
    return { draft, focus, review };
  }

  it.each([
    ["was never sent", []],
    ["was rejected before authentication", [reply(401)]],
    ["was rejected twice before authentication", [reply(401), reply(401)]],
  ])("clears a write that %s, and returns to its opener", (_name, failures) => {
    const { draft, focus } = dismissAfter(failures);
    expect(draft).toEqual({ review: null, reviewOpen: false });
    expect(focus).toBe("fictional-opener");
  });

  it.each([
    ["the response is lost", [lost]],
    ["a lost original meets an expired session", [lost, reply(401)]],
    ["a lost original meets a denial", [lost, reply(401), reply(403)]],
    ["a retry after authentication is lost", [reply(401), lost]],
  ])("keeps the same write to resume when %s", (_name, failures) => {
    const { draft, focus, review } = dismissAfter(failures);
    expect(draft.review).toBe(review);
    expect(draft.reviewOpen).toBe(false);
    expect(focus).toBe("resume");
  });
});

describe("displayed view restrictions", () => {
  it("names the pause first, then a node outside the result", () => {
    const change = "change fictional settings";
    expect(viewBlock(false, false, change)).toBe("");
    expect(viewBlock(true, true, change)).toBe(
      "Resume live updates before you change fictional settings.",
    );
    expect(viewBlock(false, true, change)).toBe(
      "Clear the filters before you change fictional settings.",
    );
  });
});
