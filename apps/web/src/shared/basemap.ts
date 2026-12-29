export const BASEMAP_STYLE = "https://tiles.openfreemap.org/styles/positron";

export const BASEMAP_STORAGE_KEY = "bunnyui.basemap";

export function readBasemap(): string {
  try {
    return localStorage.getItem(BASEMAP_STORAGE_KEY) === "none"
      ? ""
      : BASEMAP_STYLE;
  } catch {
    return BASEMAP_STYLE;
  }
}

export function storeBasemap(value: string): void {
  try {
    if (value === "") localStorage.setItem(BASEMAP_STORAGE_KEY, "none");
    else localStorage.removeItem(BASEMAP_STORAGE_KEY);
  } catch {
    // The current map still uses the choice when the browser refuses storage.
  }
}
