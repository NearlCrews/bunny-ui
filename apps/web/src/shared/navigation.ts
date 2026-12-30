/** Other clicks belong to the browser, for example to open a new tab. */
export const isPlainClick = (event: MouseEvent): boolean =>
  event.button === 0 &&
  !event.metaKey &&
  !event.ctrlKey &&
  !event.shiftKey &&
  !event.altKey;

export const FLEET_PATH = "/settings/radios";
export const fleetHref = (id: string): string =>
  `${FLEET_PATH}/${encodeURIComponent(id)}`;

export function fleetViewHref(href: string, held: boolean): string {
  return held ? `${href}?view=history` : href;
}

export const historicalFleetView = (query?: string): boolean =>
  new URLSearchParams(query).get("view") === "history";
