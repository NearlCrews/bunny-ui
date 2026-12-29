import { ApiError } from "../../shared/api";

/** A reviewed write that can outlive its dialog, its component, and a session. */
export interface ReviewedWrite {
  /** The write was sent at least once, even if the service rejected it. */
  attempted: boolean;
  /**
   * An attempt may have been recorded without a confirmed response, so
   * dismissal keeps the original request.
   */
  uncertain?: boolean;
}

/** The part of a panel draft that holds its reviewed write. */
export interface ReviewDraft {
  review: ReviewedWrite | null;
  reviewOpen: boolean;
}

/**
 * Record an attempt, and return a check for whether its failure settles the
 * reviewed write. The service checks access before it looks up a recorded
 * request. A denial therefore proves only that this attempt did not write, not
 * that an earlier attempt with a lost response failed.
 */
export function beginAttempt(
  review: ReviewedWrite,
): (failure: unknown) => boolean {
  const earlier = review.uncertain ?? false;
  review.attempted = true;
  review.uncertain = true;
  return (failure) => {
    if (!(failure instanceof ApiError)) return false;
    if (failure.status === 401 || failure.status === 403) {
      review.uncertain = earlier;
      return failure.status === 403 && !earlier;
    }
    return [400, 404, 409, 422].includes(failure.status);
  };
}

/**
 * Close the review, and return the name of the control that takes focus. Only a
 * write that may have been recorded is kept to resume. A write that was never
 * sent, or that was certainly rejected, is cleared so that editing can continue
 * from its opener. Do not call this while an attempt is in progress.
 */
export function dismissReview(draft: ReviewDraft, opener: string): string {
  draft.reviewOpen = false;
  if (draft.review?.uncertain) return "resume";
  draft.review = null;
  return opener;
}

/** Why the shown view blocks a change, such as "move this radio", or an empty string. */
export function viewBlock(
  paused: boolean,
  outside: boolean,
  change: string,
): string {
  if (paused) return `Resume live updates before you ${change}.`;
  return outside ? `Clear the filters before you ${change}.` : "";
}
