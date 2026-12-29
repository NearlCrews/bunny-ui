import {
  ApiError,
  errorMessage,
  isUnauthorized,
  MutationKey,
} from "../../shared/api";
import { type FocusTarget, keepFocus } from "../../shared/focus";

/** One change of the stored settings at a time, and what its section shows about it. */
export class SettingsChange<Stored> {
  /** The change that is running, or nothing. */
  working = $state("");
  error = $state("");
  status = $state("");
  readonly #keys = new MutationKey();

  constructor(
    /** Without a value, the stored state must be read again. */
    private readonly onchanged: (next?: Stored) => void,
    private readonly onexpired: () => void,
    private readonly fallback: FocusTarget,
  ) {}

  clear(): void {
    this.error = this.status = "";
  }

  /** The body names the request, so that a repeated one changes nothing twice. */
  async run(
    kind: string,
    body: unknown,
    work: (key: string) => Promise<Stored>,
    done: string,
  ): Promise<boolean> {
    if (this.working) return false;
    let saved = false;
    // The pressed button is disabled during the change and can disappear after it.
    await keepFocus(async () => {
      this.working = kind;
      this.clear();
      try {
        this.onchanged(await work(this.#keys.forBody(body)));
        this.forget();
        this.status = done;
        saved = true;
      } catch (failure) {
        if (isUnauthorized(failure)) this.onexpired();
        else {
          this.error = errorMessage(failure);
          if (failure instanceof ApiError) this.onchanged();
        }
      } finally {
        this.working = "";
      }
    }, [this.fallback]);
    return saved;
  }

  /** Drop the last body, which can hold a secret. */
  forget(): void {
    this.#keys.reset();
  }
}
