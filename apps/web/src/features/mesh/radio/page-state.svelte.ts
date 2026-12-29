import { onDestroy } from "svelte";
import { ApiError, errorMessage, isUnauthorized } from "../../../shared/api";
import {
  beginAttempt,
  dismissReview,
  type ReviewDraft,
  type ReviewedWrite,
} from "../review-actions";

/** One read at a time. A new read replaces the earlier one. */
export class PageRead {
  loading = $state(false);
  error = $state("");
  private controller: AbortController | null = null;
  private readonly onexpired: () => void;

  constructor(onexpired: () => void) {
    this.onexpired = onexpired;
    onDestroy(() => this.stop());
  }

  /** A quiet read shows no progress, and keeps an error until it succeeds. */
  async run(
    work: (signal: AbortSignal) => Promise<void>,
    quiet = false,
  ): Promise<void> {
    this.stop();
    const controller = new AbortController();
    this.controller = controller;
    if (!quiet) {
      this.loading = true;
      this.error = "";
    }
    try {
      await work(controller.signal);
      if (!controller.signal.aborted) this.error = "";
    } catch (failure) {
      if (controller.signal.aborted) return;
      if (isUnauthorized(failure)) this.onexpired();
      else this.error = errorMessage(failure);
    } finally {
      if (this.controller === controller) this.controller = null;
      if (!controller.signal.aborted) this.loading = false;
    }
  }

  stop(): void {
    this.controller?.abort();
    this.controller = null;
    this.loading = false;
  }
}

/** A read that answers 404 has nothing to show. */
export async function readOrNull<T>(work: Promise<T>): Promise<T | null> {
  try {
    return await work;
  } catch (failure) {
    if (failure instanceof ApiError && failure.status === 404) return null;
    throw failure;
  }
}

type Draft<T extends ReviewedWrite> = ReviewDraft & { review: T | null };

/**
 * A change that a person confirms in a dialog. It lives in the draft of its radio,
 * so a request without an answer can be sent again with the same key.
 */
export class Review<T extends ReviewedWrite> {
  saving = $state(false);
  error = $state("");
  /** Names the control that opens the dialog again. */
  returnTo = "";
  private readonly draft: () => Draft<T>;
  private readonly onexpired: () => void;
  private readonly controller = new AbortController();

  constructor(draft: () => Draft<T>, onexpired: () => void) {
    this.draft = draft;
    this.onexpired = onexpired;
    onDestroy(() => this.controller.abort());
  }

  get current(): T | null {
    return this.draft().review;
  }

  get open(): boolean {
    const draft = this.draft();
    return draft.review !== null && draft.reviewOpen;
  }

  /** It may already be recorded, so nothing else can start before it is settled. */
  get waiting(): boolean {
    return this.current !== null && !this.open;
  }

  start(review: T): void {
    const draft = this.draft();
    if (draft.review) return;
    this.error = "";
    draft.review = review;
    draft.reviewOpen = true;
  }

  resume(): void {
    this.draft().reviewOpen = true;
  }

  /** `true` when it is recorded, and `false` when it certainly is not. */
  async confirm(
    send: (review: T, signal: AbortSignal) => Promise<void>,
  ): Promise<boolean | null> {
    const draft = this.draft();
    const review = draft.review;
    if (!review || this.saving) return null;
    const { signal } = this.controller;
    const settle = (result: boolean): boolean => {
      draft.review = null;
      draft.reviewOpen = false;
      return result;
    };
    this.returnTo = "";
    this.saving = true;
    this.error = "";
    const settles = beginAttempt(review);
    try {
      await send(review, signal);
      return signal.aborted ? null : settle(true);
    } catch (failure) {
      if (signal.aborted) return null;
      if (isUnauthorized(failure)) this.onexpired();
      else this.error = errorMessage(failure);
      return settles(failure) ? settle(false) : null;
    } finally {
      if (!signal.aborted) this.saving = false;
    }
  }

  /** `opener` names the control that opened the dialog. */
  dismiss(opener: string): void {
    if (!this.saving) this.returnTo = dismissReview(this.draft(), opener);
  }
}
