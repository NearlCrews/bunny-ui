const storageKey = "bunnyui.packets";

/** Off at first, because a map that moves by itself distracts. */
export function readPackets(): boolean {
  try {
    return localStorage.getItem(storageKey) === "on";
  } catch {
    return false;
  }
}

export function storePackets(on: boolean): void {
  try {
    if (on) localStorage.setItem(storageKey, "on");
    else localStorage.removeItem(storageKey);
  } catch {
    // The current map still uses the choice when the browser refuses storage.
  }
}
