/** Which kinds of traffic lines are shown on the geographic map. */
export interface TrafficVisibility {
  radio: boolean;
  mqtt: boolean;
}

export const DEFAULT_TRAFFIC_VISIBILITY: TrafficVisibility = {
  radio: true,
  mqtt: true,
};

export function normalizeTrafficVisibility(
  value?: TrafficVisibility,
): TrafficVisibility {
  return {
    radio: value?.radio ?? true,
    mqtt: value?.mqtt ?? true,
  };
}

export function isLinkTypeVisible(
  isMqtt: boolean,
  visibility = DEFAULT_TRAFFIC_VISIBILITY,
): boolean {
  return isMqtt ? visibility.mqtt : visibility.radio;
}

const storageKey = "bunnyui.traffic";
const linesKey = "bunnyui.lines";

/** Whether the person wants every known connection. Null: they did not choose. */
export function readShowAll(): boolean | null {
  try {
    const value = localStorage.getItem(linesKey);
    if (value === "all") return true;
    if (value === "own") return false;
  } catch {
    // Without storage, the size of the mesh decides on every visit.
  }
  return null;
}

export function storeShowAll(value: boolean | null): void {
  try {
    if (value === null) localStorage.removeItem(linesKey);
    else localStorage.setItem(linesKey, value ? "all" : "own");
  } catch {
    // The drawing still uses the choice when the browser refuses storage.
  }
}

export function readTrafficVisibility(): TrafficVisibility {
  try {
    const value = localStorage.getItem(storageKey);
    if (value === "radio") return { radio: true, mqtt: false };
    if (value === "mqtt") return { radio: false, mqtt: true };
    if (value === "none") return { radio: false, mqtt: false };
  } catch {
    // Without storage, every visit starts with both on.
  }
  return { ...DEFAULT_TRAFFIC_VISIBILITY };
}

export function storeTrafficVisibility(value: TrafficVisibility): void {
  try {
    if (value.radio && value.mqtt) localStorage.removeItem(storageKey);
    else if (value.radio) localStorage.setItem(storageKey, "radio");
    else if (value.mqtt) localStorage.setItem(storageKey, "mqtt");
    else localStorage.setItem(storageKey, "none");
  } catch {
    // The map still uses the choice when the browser refuses storage.
  }
}
