import {
  isRevisionConflict,
  MutationKey,
  mayHaveArrived,
} from "../../shared/api";

export interface Attempt<Body> {
  /** Null while the connection does not exist yet. */
  readonly id: string | null;
  readonly body: Readonly<Body>;
  readonly key: string;
}

/** What a failed save means for the form. */
export type Outcome =
  /** It may be stored. Only the same request again gives a sure answer. */
  | "uncertain"
  /** The form shows old settings. */
  | "conflict"
  /** Nothing was stored, and the answers can change. */
  | "rejected";

/** Keeps the exact request until the server confirms it. */
export class SaveTracker<Body extends object> {
  readonly #keys = new MutationKey();
  #frozen: Attempt<Body> | null = null;

  get pending(): Attempt<Body> | null {
    return this.#frozen;
  }

  prepare(id: string | null, body: Body): Attempt<Body> {
    return (
      this.#frozen ??
      Object.freeze({
        id,
        body: Object.freeze({ ...body }),
        key: this.#keys.forBody({ id, body }),
      })
    );
  }

  fail(attempt: Attempt<Body>, failure: unknown): Outcome {
    if (isRevisionConflict(failure)) {
      this.reset();
      return "conflict";
    }
    if (mayHaveArrived(failure)) this.#frozen ??= attempt;
    // A refused repeat does not prove that the first request never arrived.
    if (this.#frozen) return "uncertain";
    this.reset();
    return "rejected";
  }

  /** Forgets the request, which can hold a password. */
  reset(): void {
    this.#frozen = null;
    this.#keys.reset();
  }
}
