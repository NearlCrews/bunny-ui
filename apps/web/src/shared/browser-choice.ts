/** A choice that this browser keeps, and that all of its tabs follow. "device" is the default. */
export class BrowserChoice<Value extends string> {
  readonly #key: string;
  readonly #values: readonly Value[];
  readonly #onchange: () => void;
  #choice: Value | "device" | undefined;

  constructor(key: string, values: readonly Value[], onchange: () => void) {
    this.#key = key;
    this.#values = values;
    this.#onchange = onchange;
  }

  #stored(): Value | "device" {
    try {
      const stored = localStorage.getItem(this.#key);
      return this.#values.find((value) => value === stored) ?? "device";
    } catch {
      return "device";
    }
  }

  read(): Value | "device" {
    return this.#choice ?? this.#stored();
  }

  choose(next: Value | "device"): void {
    this.#choice = next;
    try {
      if (next === "device") localStorage.removeItem(this.#key);
      else localStorage.setItem(this.#key, next);
    } catch {
      // Keep the choice in this tab when the browser refuses storage.
    }
    this.#onchange();
  }

  readonly #sync = (event: StorageEvent): void => {
    if (event.key !== this.#key && event.key !== null) return;
    try {
      if (event.storageArea !== localStorage) return;
    } catch {
      return;
    }
    this.#choice = this.#stored();
    this.#onchange();
  };

  /** Follow the other tabs. */
  start(): void {
    window.addEventListener("storage", this.#sync);
  }
}
